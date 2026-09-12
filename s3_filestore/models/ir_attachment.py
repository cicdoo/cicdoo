import logging
import resource
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg2
from werkzeug.exceptions import NotFound

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.http import STATIC_CACHE_LONG, Stream
from odoo.sql_db import db_connect
from odoo.tools import config, human_size
from odoo.tools.mimetypes import guess_mimetype

_logger = logging.getLogger(__name__)

try:
    import boto3
    from botocore.exceptions import ClientError
except ImportError:
    boto3 = None

    class ClientError(Exception):
        pass
    _logger.warning("boto3 is not installed, S3 filestore storage will not be available")

S3_MARKER = 's3://'
MAX_SYNC_SLOTS = 8  # matches the _get_sync_concurrency() ceiling
_ASSET_BUNDLE_MIMETYPES = ('text/css', 'application/javascript')


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    @api.model
    def _storage(self):
        if self.env['ir.config_parameter'].sudo().get_param('database.is_neutralized'):
            return 'file'
        return super()._storage()

    @api.model
    def _get_s3_bucket(self):
        if boto3 is None:
            raise UserError(
                "The 'boto3' python library is required to use S3 storage. "
                "Please install it in the Odoo environment."
            )
        icp = self.env['ir.config_parameter'].sudo()
        bucket_name = icp.get_param('s3_filestore.bucket_name')
        if not bucket_name:
            raise UserError(
                "S3 storage is enabled but no bucket is configured. "
                "Please set the 's3_filestore.bucket_name' system parameter."
            )
        region = icp.get_param('s3_filestore.region')
        endpoint_url = icp.get_param('s3_filestore.endpoint_url')
        access_key = icp.get_param('s3_filestore.access_key_id')
        secret_key = icp.get_param('s3_filestore.secret_access_key')

        session = boto3.session.Session(
            aws_access_key_id=access_key or None,
            aws_secret_access_key=secret_key or None,
            region_name=region or None,
        )
        s3_resource = session.resource('s3', endpoint_url=endpoint_url or None)
        return s3_resource.Bucket(bucket_name)

    @api.model
    def _check_s3_access_allowed(self, action):
        if not self.env['ir.config_parameter'].sudo().get_param('database.is_neutralized'):
            return
        _logger.error(
            "S3 filestore: blocked attempt to %s attachment data on a neutralized database", action)
        raise UserError(_(
            "This database has been neutralized: %(action)s attachments on S3 storage is "
            "disabled. Only the local filestore is used on neutralized databases.",
            action=action,
        ))

    @api.model
    def _get_s3_key_prefix(self):
        prefix = self.env['ir.config_parameter'].sudo().get_param('s3_filestore.key_prefix')
        return prefix.strip('/') + '/' if prefix else ''

    @api.model
    def _get_s3_public_url(self, key):
        icp = self.env['ir.config_parameter'].sudo()
        base = icp.get_param('s3_filestore.public_url')
        if not base:
            return None
        return base.rstrip('/') + '/' + key

    @api.model
    def _get_cron_time_budget(self):
        """Best-effort ceiling for the sync loop so it self-reschedules
        before Odoo's own cron watchdog kills the worker. Mirrors the
        limit_time_real_cron fallback in
        odoo.service.server.PreforkServer.__init__.
        """
        limit_cron = config['limit_time_real_cron']
        effective = config['limit_time_real'] if limit_cron == -1 else limit_cron
        if not effective or effective <= 0:
            return 300
        return int(effective * 0.75)

    @api.model
    def _get_cron_cpu_budget(self):
        """CPU-time ceiling mirroring limit_time_cpu, so the sync loop
        self-reschedules before Odoo's RLIMIT_CPU watchdog kills the whole
        worker process (SIGXCPU accounting is process-wide, so the
        thread-pooled sync workers count against it too, not just the
        thread running this loop).
        """
        limit_cpu = config['limit_time_cpu']
        if not limit_cpu or limit_cpu <= 0:
            return None
        return limit_cpu * 0.75

    @api.model
    def _get_process_cpu_time(self):
        usage = resource.getrusage(resource.RUSAGE_SELF)
        return usage.ru_utime + usage.ru_stime

    @api.model
    def _get_sync_stale_timeout(self):
        icp = self.env['ir.config_parameter'].sudo()
        return int(icp.get_param('s3_filestore.sync_stale_timeout', '3600') or '3600')

    @api.model
    def _is_sync_stale(self, started_at_param):
        icp = self.env['ir.config_parameter'].sudo()
        started_at = icp.get_param(started_at_param)
        if not started_at:
            return True
        elapsed = (fields.Datetime.now() - fields.Datetime.from_string(started_at)).total_seconds()
        return elapsed > self._get_sync_stale_timeout()

    @api.model
    def _get_s3_cors_origins(self):
        icp = self.env['ir.config_parameter'].sudo()
        configured = icp.get_param('s3_filestore.cors_allowed_origins')
        if configured:
            return sorted({o.strip() for o in configured.split(',') if o.strip()})
        base_url = icp.get_param('web.base.url')
        return [base_url] if base_url else []

    @api.model
    def _ensure_s3_cors(self):
        self._check_s3_access_allowed(_("configuring"))
        bucket = self._get_s3_bucket()
        client = bucket.meta.client
        origins = set(self._get_s3_cors_origins())
        required_expose = {'ETag', 'Content-Length', 'Content-Range', 'Accept-Ranges'}

        try:
            existing = client.get_bucket_cors(Bucket=bucket.name).get('CORSRules', [])
        except ClientError:
            existing = []

        rules = []
        patched = False
        for rule in existing:
            methods = {m.upper() for m in rule.get('AllowedMethods', [])}
            if 'GET' in methods:
                rule_origins = set(rule.get('AllowedOrigins', []))
                if '*' not in rule_origins:
                    rule_origins |= origins
                rule['AllowedOrigins'] = sorted(rule_origins)
                rule['ExposeHeaders'] = sorted(set(rule.get('ExposeHeaders', [])) | required_expose)
                patched = True
            rules.append(rule)

        if not patched:
            if not origins:
                _logger.warning(
                    "Cannot configure S3 bucket CORS: no origin known. Set the "
                    "'s3_filestore.cors_allowed_origins' system parameter to your "
                    "public Odoo URL(s); PDF/preview will stay broken until then."
                )
                return
            rules.append({
                'AllowedMethods': ['GET'],
                'AllowedOrigins': sorted(origins),
                'AllowedHeaders': ['*'],
                'ExposeHeaders': sorted(required_expose),
                'MaxAgeSeconds': 3600,
            })

        try:
            client.put_bucket_cors(Bucket=bucket.name, CORSConfiguration={'CORSRules': rules})
        except ClientError:
            _logger.warning("Failed to configure CORS on S3 bucket %s", bucket.name, exc_info=True)

    @api.model
    def _get_storage_domain(self):
        if self._storage() == 's3':
            return [
                '|',
                '&', ('db_datas', '!=', False), ('file_size', '>', 0),
                '&', ('store_fname', '!=', False), ('store_fname', 'not like', 's3://%'),
            ]
        return super()._get_storage_domain()

    @api.model
    def _get_pending_s3_domain(self):
        return Domain.AND([
            self._get_storage_domain(),
            ['&', ('type', '=', 'binary'), '|', ('res_field', '=', False), ('res_field', '!=', False)],
        ])

    @api.model
    def _get_pending_local_domain(self):
        return Domain.AND([
            [('type', '=', 'binary'), ('store_fname', 'like', 's3://%')],
            ['|', ('res_field', '=', False), ('res_field', '!=', False)],
        ])

    @api.model
    def _report_sync_progress(self, prefix, slot, attach):
        icp = self.env['ir.config_parameter'].sudo()
        icp.set_param(f'{prefix}.slot_{slot}.file_id', str(attach.id))
        icp.set_param(f'{prefix}.slot_{slot}.file_name', attach.name or '')
        icp.set_param(f'{prefix}.slot_{slot}.store_fname', attach.store_fname or '')
        icp.set_param(f'{prefix}.slot_{slot}.file_size', str(attach.file_size or 0))

    @api.model
    def _clear_sync_progress_slots(self, prefix):
        icp = self.env['ir.config_parameter'].sudo()
        for slot in range(MAX_SYNC_SLOTS):
            icp.set_param(f'{prefix}.slot_{slot}.file_id', '0')
            icp.set_param(f'{prefix}.slot_{slot}.file_name', '')
            icp.set_param(f'{prefix}.slot_{slot}.store_fname', '')
            icp.set_param(f'{prefix}.slot_{slot}.file_size', '0')

    @api.model
    def _get_active_sync_files(self, prefix):
        icp = self.env['ir.config_parameter'].sudo()
        active = []
        for slot in range(MAX_SYNC_SLOTS):
            name = icp.get_param(f'{prefix}.slot_{slot}.file_name')
            if name:
                size = int(icp.get_param(f'{prefix}.slot_{slot}.file_size', '0') or '0')
                active.append({
                    'slot': slot,
                    'id': int(icp.get_param(f'{prefix}.slot_{slot}.file_id', '0') or '0'),
                    'name': name,
                    'store_fname': icp.get_param(f'{prefix}.slot_{slot}.store_fname', ''),
                    'size': human_size(size),
                })
        return active

    @api.model
    def _sync_ids_to_s3(self, env, ids, on_progress=None):
        """Migrate the given attachment ids to S3 using env's cursor.

        Returns a list of (id, error) for the ones that failed.
        """
        failures = []
        for attach in env['ir.attachment'].browse(ids):
            if on_progress is not None:
                on_progress(attach)
            try:
                attach.write({'raw': attach.raw, 'mimetype': attach.mimetype})
            except Exception:
                _logger.exception("Failed to sync attachment %s to S3", attach.id)
                failures.append((attach.id, repr(sys.exc_info()[1])))
        return failures

    @api.model
    def _sync_ids_from_s3(self, env, ids, on_progress=None):
        """Migrate the given attachment ids from S3 back to local disk using env's cursor.

        Returns a list of (id, error) for the ones that failed.
        """
        failures = []
        for attach in env['ir.attachment'].browse(ids):
            if on_progress is not None:
                on_progress(attach)
            try:
                attach.write({'raw': attach.raw, 'mimetype': attach.mimetype})
            except Exception:
                _logger.exception("Failed to sync attachment %s back from S3", attach.id)
                failures.append((attach.id, repr(sys.exc_info()[1])))
        return failures

    @api.model
    def _sync_chunk_to_s3_worker(self, dbname, uid, context, ids, slot):
        with db_connect(dbname).cursor() as cr:
            env = api.Environment(cr, uid, context)
            on_progress = lambda attach: env['ir.attachment']._report_sync_progress(
                's3_filestore.sync', slot, attach)
            failures = env['ir.attachment']._sync_ids_to_s3(env, ids, on_progress=on_progress)
            cr.commit()
        return failures

    @api.model
    def _sync_chunk_from_s3_worker(self, dbname, uid, context, ids, slot):
        with db_connect(dbname).cursor() as cr:
            env = api.Environment(cr, uid, context)
            on_progress = lambda attach: env['ir.attachment']._report_sync_progress(
                's3_filestore.sync_back', slot, attach)
            failures = env['ir.attachment']._sync_ids_from_s3(env, ids, on_progress=on_progress)
            cr.commit()
        return failures

    @api.model
    def _get_sync_concurrency(self):
        icp = self.env['ir.config_parameter'].sudo()
        concurrency = int(icp.get_param('s3_filestore.sync_concurrency', '4') or '4')
        return max(1, min(concurrency, 8))

    @api.model
    def _register_sync_failures(self, icp, failures, count_param, last_error_param):
        if not failures:
            return
        failed_count = int(icp.get_param(count_param, '0') or '0')
        icp.set_param(count_param, str(failed_count + len(failures)))
        last_id, last_error = failures[-1]
        icp.set_param(last_error_param, str(last_id) + ': ' + last_error)

    @api.model
    def _register_stuck_pending_as_failures(self, icp, pending_ids, count_param, last_error_param):
        _logger.error(
            "S3 filestore: %d attachment(s) did not leave the pending set after a sync "
            "attempt (ids: %s); marking as failed and stopping instead of looping forever",
            len(pending_ids), pending_ids)
        failures = [(pid, "did not leave the pending set after being synced") for pid in pending_ids]
        self._register_sync_failures(icp, failures, count_param, last_error_param)

    @api.model
    def _sync_batch_to_s3(self, batch_size=100):
        """Migrate up to batch_size pending attachments to S3.

        Does not commit, so tests can call it directly on the test cursor
        (mirrors _gc_file_store_unsafe vs _gc_file_store). Returns whether
        there is more work left to do.
        """
        self._check_s3_access_allowed(_("syncing"))
        icp = self.env['ir.config_parameter'].sudo()
        pending_ids = self.search(self._get_pending_s3_domain(), limit=batch_size).ids
        if not pending_ids:
            icp.set_param('s3_filestore.sync_state', 'done')
            icp.set_param('s3_filestore.sync_finished_at', fields.Datetime.now())
            return False

        failures = self._sync_ids_to_s3(self.env, pending_ids)
        self._register_sync_failures(icp, failures, 's3_filestore.sync_failed_count', 's3_filestore.sync_last_error')
        return True

    @api.model
    def _cron_sync_to_s3(self, batch_size=100, time_budget=None, cpu_budget=None):
        icp = self.env['ir.config_parameter'].sudo()
        try:
            self._check_s3_access_allowed(_("syncing"))
        except UserError as e:
            icp.set_param('s3_filestore.sync_state', 'blocked')
            icp.set_param('s3_filestore.sync_last_error', str(e))
            self._clear_sync_progress_slots('s3_filestore.sync')
            return
        if self._storage() != 's3':
            icp.set_param('s3_filestore.sync_state', 'idle')
            self._clear_sync_progress_slots('s3_filestore.sync')
            return

        self._ensure_s3_cors()

        was_running = icp.get_param('s3_filestore.sync_state') == 'running'
        icp.set_param('s3_filestore.sync_state', 'running')
        if not was_running:
            icp.set_param('s3_filestore.sync_started_at', fields.Datetime.now())
        start = time.time()
        if time_budget is None:
            time_budget = self._get_cron_time_budget()
        if cpu_budget is None:
            cpu_budget = self._get_cron_cpu_budget()
        cpu_start = self._get_process_cpu_time()
        concurrency = self._get_sync_concurrency()

        previous_pending_ids = None
        while True:
            pending_ids = self.search(self._get_pending_s3_domain(), limit=batch_size).ids
            if not pending_ids:
                icp.set_param('s3_filestore.sync_state', 'done')
                icp.set_param('s3_filestore.sync_finished_at', fields.Datetime.now())
                self._clear_sync_progress_slots('s3_filestore.sync')
                break

            if previous_pending_ids is not None and set(pending_ids) == previous_pending_ids:
                self._register_stuck_pending_as_failures(
                    icp, pending_ids, 's3_filestore.sync_failed_count', 's3_filestore.sync_last_error')
                icp.set_param('s3_filestore.sync_state', 'done')
                icp.set_param('s3_filestore.sync_finished_at', fields.Datetime.now())
                self._clear_sync_progress_slots('s3_filestore.sync')
                break
            previous_pending_ids = set(pending_ids)

            if concurrency <= 1:
                on_progress = lambda attach: self._report_sync_progress('s3_filestore.sync', 0, attach)
                failures = self._sync_ids_to_s3(self.env, pending_ids, on_progress=on_progress)
            else:
                chunks_by_slot = [(i, pending_ids[i::concurrency]) for i in range(concurrency)]
                chunks_by_slot = [(i, c) for i, c in chunks_by_slot if c]
                dbname, uid, context = self.env.cr.dbname, self.env.uid, self.env.context
                with ThreadPoolExecutor(max_workers=len(chunks_by_slot)) as executor:
                    results = list(executor.map(
                        lambda item: self._sync_chunk_to_s3_worker(dbname, uid, context, item[1], item[0]),
                        chunks_by_slot))
                failures = [f for chunk_failures in results for f in chunk_failures]

            self._register_sync_failures(
                icp, failures, 's3_filestore.sync_failed_count', 's3_filestore.sync_last_error')
            self.env.cr.commit()

            if time.time() - start > time_budget or (
                cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget
            ):
                self._refresh_s3_stats()
                self._clear_sync_progress_slots('s3_filestore.sync')
                self.env.cr.commit()
                self.env.ref('s3_filestore.ir_cron_sync_to_s3')._trigger()
                return
        self._refresh_s3_stats()

    @api.model
    def _sync_batch_from_s3(self, batch_size=100):
        """Migrate up to batch_size attachments still stored on S3 back to local disk.

        Does not commit, so tests can call it directly on the test cursor
        (mirrors _sync_batch_to_s3). Returns whether there is more work left to do.
        """
        self._check_s3_access_allowed(_("syncing"))
        icp = self.env['ir.config_parameter'].sudo()
        pending_ids = self.search(self._get_pending_local_domain(), limit=batch_size).ids
        if not pending_ids:
            icp.set_param('s3_filestore.sync_back_state', 'done')
            icp.set_param('s3_filestore.sync_back_finished_at', fields.Datetime.now())
            return False

        failures = self._sync_ids_from_s3(self.env, pending_ids)
        self._register_sync_failures(
            icp, failures, 's3_filestore.sync_back_failed_count', 's3_filestore.sync_back_last_error')
        return True

    @api.model
    def _cron_sync_from_s3(self, batch_size=100, time_budget=None, cpu_budget=None):
        icp = self.env['ir.config_parameter'].sudo()
        try:
            self._check_s3_access_allowed(_("syncing"))
        except UserError as e:
            icp.set_param('s3_filestore.sync_back_state', 'blocked')
            icp.set_param('s3_filestore.sync_back_last_error', str(e))
            self._clear_sync_progress_slots('s3_filestore.sync_back')
            return
        if self._storage() == 's3':
            icp.set_param('s3_filestore.sync_back_state', 'idle')
            self._clear_sync_progress_slots('s3_filestore.sync_back')
            return

        was_running = icp.get_param('s3_filestore.sync_back_state') == 'running'
        icp.set_param('s3_filestore.sync_back_state', 'running')
        if not was_running:
            icp.set_param('s3_filestore.sync_back_started_at', fields.Datetime.now())
        start = time.time()
        if time_budget is None:
            time_budget = self._get_cron_time_budget()
        if cpu_budget is None:
            cpu_budget = self._get_cron_cpu_budget()
        cpu_start = self._get_process_cpu_time()
        concurrency = self._get_sync_concurrency()

        previous_pending_ids = None
        while True:
            pending_ids = self.search(self._get_pending_local_domain(), limit=batch_size).ids
            if not pending_ids:
                icp.set_param('s3_filestore.sync_back_state', 'done')
                icp.set_param('s3_filestore.sync_back_finished_at', fields.Datetime.now())
                self._clear_sync_progress_slots('s3_filestore.sync_back')
                break

            if previous_pending_ids is not None and set(pending_ids) == previous_pending_ids:
                self._register_stuck_pending_as_failures(
                    icp, pending_ids, 's3_filestore.sync_back_failed_count', 's3_filestore.sync_back_last_error')
                icp.set_param('s3_filestore.sync_back_state', 'done')
                icp.set_param('s3_filestore.sync_back_finished_at', fields.Datetime.now())
                self._clear_sync_progress_slots('s3_filestore.sync_back')
                break
            previous_pending_ids = set(pending_ids)

            if concurrency <= 1:
                on_progress = lambda attach: self._report_sync_progress('s3_filestore.sync_back', 0, attach)
                failures = self._sync_ids_from_s3(self.env, pending_ids, on_progress=on_progress)
            else:
                chunks_by_slot = [(i, pending_ids[i::concurrency]) for i in range(concurrency)]
                chunks_by_slot = [(i, c) for i, c in chunks_by_slot if c]
                dbname, uid, context = self.env.cr.dbname, self.env.uid, self.env.context
                with ThreadPoolExecutor(max_workers=len(chunks_by_slot)) as executor:
                    results = list(executor.map(
                        lambda item: self._sync_chunk_from_s3_worker(dbname, uid, context, item[1], item[0]),
                        chunks_by_slot))
                failures = [f for chunk_failures in results for f in chunk_failures]

            self._register_sync_failures(
                icp, failures, 's3_filestore.sync_back_failed_count', 's3_filestore.sync_back_last_error')
            self.env.cr.commit()

            if time.time() - start > time_budget or (
                cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget
            ):
                self._refresh_s3_stats()
                self._clear_sync_progress_slots('s3_filestore.sync_back')
                self.env.cr.commit()
                self.env.ref('s3_filestore.ir_cron_sync_from_s3')._trigger()
                return
        self._refresh_s3_stats()

    @api.model
    def _refresh_s3_stats(self):
        """Recompute the dashboard counts in a single sequential pass over
        ir_attachment and cache them in ir.config_parameter.

        Does not commit, so tests can call it directly on the test cursor
        (mirrors _sync_batch_to_s3). The dashboard (get_s3_sync_status) only
        ever reads the cache, so this is the only place that scans the table.
        """
        icp = self.env['ir.config_parameter'].sudo()
        self.env.cr.execute("""
            SELECT
                count(*) FILTER (WHERE type = 'binary') AS total_count,
                count(*) FILTER (WHERE type = 'binary' AND store_fname LIKE 's3://%') AS synced_count,
                count(*) FILTER (
                    WHERE type = 'binary' AND (
                        (db_datas IS NOT NULL AND file_size > 0)
                        OR (store_fname IS NOT NULL AND store_fname NOT LIKE 's3://%')
                    )
                ) AS pending_count
            FROM ir_attachment
        """)
        total_count, synced_count, pending_count = self.env.cr.fetchone()
        icp.set_param('s3_filestore.stats_total_count', str(total_count))
        icp.set_param('s3_filestore.stats_synced_count', str(synced_count))
        icp.set_param('s3_filestore.stats_pending_count', str(pending_count if self._storage() == 's3' else 0))
        icp.set_param(
            's3_filestore.stats_pending_local_count',
            str(synced_count if self._storage() != 's3' else 0))
        icp.set_param('s3_filestore.stats_computed_at', fields.Datetime.now())

    @api.model
    def _cron_refresh_stats(self):
        self._refresh_s3_stats()
        self.env.cr.commit()

    @api.model
    def refresh_s3_stats_now(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("You are not allowed to access the S3 filestore dashboard."))
        self.env.ref('s3_filestore.ir_cron_refresh_stats')._trigger()

    @api.model
    def get_s3_sync_status(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("You are not allowed to access the S3 filestore dashboard."))
        icp = self.env['ir.config_parameter'].sudo()
        total = int(icp.get_param('s3_filestore.stats_total_count', '0') or '0')
        synced = int(icp.get_param('s3_filestore.stats_synced_count', '0') or '0')
        pending = int(icp.get_param('s3_filestore.stats_pending_count', '0') or '0')
        pending_local = int(icp.get_param('s3_filestore.stats_pending_local_count', '0') or '0')
        return {
            'total_count': total,
            'synced_count': synced,
            'pending_count': pending,
            'pending_local_count': pending_local,
            'sync_progress': (synced / total * 100) if total else 0.0,
            'storage_backend': self._storage(),
            'is_neutralized': bool(icp.get_param('database.is_neutralized')),
            'stats_computed_at': icp.get_param('s3_filestore.stats_computed_at') or False,
            'sync_state': icp.get_param('s3_filestore.sync_state', 'idle'),
            'sync_started_at': icp.get_param('s3_filestore.sync_started_at') or False,
            'sync_finished_at': icp.get_param('s3_filestore.sync_finished_at') or False,
            'sync_failed_count': int(icp.get_param('s3_filestore.sync_failed_count', '0') or '0'),
            'sync_last_error': icp.get_param('s3_filestore.sync_last_error', ''),
            'sync_active_files': self._get_active_sync_files('s3_filestore.sync'),
            'sync_back_state': icp.get_param('s3_filestore.sync_back_state', 'idle'),
            'sync_back_started_at': icp.get_param('s3_filestore.sync_back_started_at') or False,
            'sync_back_finished_at': icp.get_param('s3_filestore.sync_back_finished_at') or False,
            'sync_back_failed_count': int(icp.get_param('s3_filestore.sync_back_failed_count', '0') or '0'),
            'sync_back_last_error': icp.get_param('s3_filestore.sync_back_last_error', ''),
            'sync_back_active_files': self._get_active_sync_files('s3_filestore.sync_back'),
        }

    @api.model
    def trigger_s3_sync(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("You are not allowed to access the S3 filestore dashboard."))
        self._check_s3_access_allowed(_("syncing"))
        icp = self.env['ir.config_parameter'].sudo()
        if icp.get_param('s3_filestore.sync_state') == 'running' and not self._is_sync_stale(
                's3_filestore.sync_started_at'):
            return {'already_running': True}
        icp.set_param('s3_filestore.sync_state', 'running')
        icp.set_param('s3_filestore.sync_started_at', fields.Datetime.now())
        icp.set_param('s3_filestore.sync_failed_count', '0')
        icp.set_param('s3_filestore.sync_last_error', '')
        self.env.ref('s3_filestore.ir_cron_sync_to_s3')._trigger()
        return {'already_running': False}

    @api.model
    def trigger_s3_sync_back(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("You are not allowed to access the S3 filestore dashboard."))
        self._check_s3_access_allowed(_("syncing"))
        if self._storage() == 's3':
            raise UserError(_(
                "Sync back only applies once attachment storage is switched away from S3. "
                "Change the 'ir_attachment.location' system parameter first."))
        icp = self.env['ir.config_parameter'].sudo()
        if icp.get_param('s3_filestore.sync_back_state') == 'running' and not self._is_sync_stale(
                's3_filestore.sync_back_started_at'):
            return {'already_running': True}
        icp.set_param('s3_filestore.sync_back_state', 'running')
        icp.set_param('s3_filestore.sync_back_started_at', fields.Datetime.now())
        icp.set_param('s3_filestore.sync_back_failed_count', '0')
        icp.set_param('s3_filestore.sync_back_last_error', '')
        self.env.ref('s3_filestore.ir_cron_sync_from_s3')._trigger()
        return {'already_running': False}

    @api.model
    def _file_read(self, fname, size=None):
        if not fname.startswith(S3_MARKER):
            return super()._file_read(fname, size=size)

        assert isinstance(self, IrAttachment)
        key = fname[len(S3_MARKER):]
        bucket = self._get_s3_bucket()
        try:
            body = bucket.Object(key).get()['Body']
            return body.read(size) if size is not None else body.read()
        except ClientError:
            _logger.exception("Failed to read s3 key %s", key)
            raise

    @api.model
    def _get_s3_key(self, checksum):
        return self._get_s3_key_prefix() + checksum[:2] + '/' + checksum

    @api.model
    def _get_path(self, bin_data, sha):
        # Core precomputes store_fname from _get_path() before calling
        # _file_write() and ignores _file_write()'s return value, so the S3
        # marker has to come from here or attachments end up with a plain
        # local-looking store_fname that _file_read/_to_http_stream won't
        # recognize as S3-backed.
        if self._storage() != 's3':
            return super()._get_path(bin_data, sha)

        return S3_MARKER + self._get_s3_key(sha), None

    @api.model
    def _file_write(self, bin_value, checksum):
        if self._storage() != 's3':
            return super()._file_write(bin_value, checksum)
        self._check_s3_access_allowed(_("uploading"))

        assert isinstance(self, IrAttachment)
        key = self._get_s3_key(checksum)
        bucket = self._get_s3_bucket()
        # Sniffed from the actual bytes being written, not self.mimetype:
        # this method is @api.model and can be called with self bound to a
        # multi-record recordset sharing one checksum, so self.mimetype
        # would risk an ensure_one() failure. R2/S3 objects with no
        # Content-Type can't be sniffed back for text formats like SVG.
        bucket.Object(key).put(Body=bin_value, ContentType=guess_mimetype(bin_value))
        return S3_MARKER + key

    @api.model
    def _file_delete(self, fname):
        if not fname.startswith(S3_MARKER):
            return super()._file_delete(fname)
        if self.env['ir.config_parameter'].sudo().get_param('database.is_neutralized'):
            _logger.info(
                "S3 filestore: skipped deleting attachment data on a neutralized database (key %s)",
                fname[len(S3_MARKER):])
            return

        assert isinstance(self, IrAttachment)
        key = fname[len(S3_MARKER):]
        self.env.cr.execute("SELECT COUNT(*) FROM ir_attachment WHERE store_fname = %s", [fname])
        if self.env.cr.fetchone()[0] == 0:
            bucket = self._get_s3_bucket()
            try:
                bucket.Object(key).delete()
            except ClientError:
                _logger.info("_file_delete deleting s3 key %s", key, exc_info=True)

    @api.autovacuum
    def _gc_file_store(self):
        if self._storage() != 's3':
            return super()._gc_file_store()

        assert isinstance(self, IrAttachment)
        cr = self.env.cr
        cr.commit()

        cr.execute("SET LOCAL lock_timeout TO '10s'")
        try:
            cr.execute("LOCK ir_attachment IN SHARE MODE")
        except psycopg2.errors.LockNotAvailable:
            cr.rollback()
            return False

        self._gc_file_store_unsafe()

        cr.commit()

    def _to_http_stream(self):
        self.ensure_one()
        if not self.store_fname or not self.store_fname.startswith(S3_MARKER):
            return super()._to_http_stream()

        assert isinstance(self, IrAttachment)
        key = self.store_fname[len(S3_MARKER):]

        if (
            self.res_model == 'ir.ui.view' and not self.res_id
            and self.mimetype in _ASSET_BUNDLE_MIMETYPES
        ):
            # Compiled asset bundles (web.assets_*.min.css/js) contain
            # root-relative url() references (fonts, images) that must
            # resolve against this server's origin. Redirecting to a
            # presigned/CDN S3 URL changes the effective base origin and
            # breaks those references (e.g. odoo_ui_icons fonts 400 on R2).
            # Stream the bytes through Odoo instead of redirecting. Website
            # editor images share the same res_model/res_id shape but are
            # not bundles, so they're excluded by mimetype and take the
            # public-URL/presigned branches below instead.
            try:
                bin_data = self._file_read(self.store_fname)
            except ClientError:
                raise NotFound()
            stream = Stream(
                mimetype=self.mimetype,
                download_name=self.name,
                etag=self.checksum,
                public=self.public,
            )
            stream.type = 'data'
            stream.data = bin_data
            stream.last_modified = self.write_date
            stream.size = len(bin_data)
            return stream

        if self.public:
            public_url = self._get_s3_public_url(key)
            if public_url:
                stream = Stream(
                    mimetype=self.mimetype,
                    download_name=self.name,
                    etag=self.checksum,
                    public=self.public,
                )
                stream.type = 'url'
                stream.max_age = STATIC_CACHE_LONG
                stream.url = public_url
                return stream

        bucket = self._get_s3_bucket()
        try:
            url = bucket.meta.client.generate_presigned_url(
                'get_object',
                Params={'Bucket': bucket.name, 'Key': key},
                ExpiresIn=300,
            )
        except ClientError:
            _logger.info("_to_http_stream generating presigned url for s3 key %s", key, exc_info=True)
            raise NotFound()

        stream = Stream(
            mimetype=self.mimetype,
            download_name=self.name,
            etag=self.checksum,
            public=self.public,
        )
        stream.type = 'url'
        stream.max_age = 300
        stream.url = url
        return stream
