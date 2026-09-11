import logging
import resource
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import psycopg2
from werkzeug.exceptions import NotFound

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.http import Stream
from odoo.osv import expression
from odoo.tools import config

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
MAX_SYNC_SLOTS = 16  # matches the sync_thread_count cap


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    @api.model
    def _get_s3_config(self):
        icp = self.env['ir.config_parameter'].sudo()
        bucket_name = icp.get_param('s3_filestore.bucket_name')
        if not bucket_name:
            raise UserError(
                "S3 storage is enabled but no bucket is configured. "
                "Please set the 's3_filestore.bucket_name' system parameter."
            )
        return {
            'bucket_name': bucket_name,
            'region': icp.get_param('s3_filestore.region'),
            'endpoint_url': icp.get_param('s3_filestore.endpoint_url'),
            'access_key': icp.get_param('s3_filestore.access_key_id'),
            'secret_key': icp.get_param('s3_filestore.secret_access_key'),
        }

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
    def _storage(self):
        if self.env['ir.config_parameter'].sudo().get_param('database.is_neutralized'):
            return 'file'
        return super()._storage()

    @api.model
    def _s3_bucket_from_config(self, config):
        """Build a boto3 Bucket from a config dict. Touches nothing on
        self.env: this is the only piece of S3 access safe to call from a
        worker thread, since the ORM cursor is not thread-safe."""
        if boto3 is None:
            raise UserError(
                "The 'boto3' python library is required to use S3 storage. "
                "Please install it in the Odoo environment."
            )
        session = boto3.session.Session(
            aws_access_key_id=config['access_key'] or None,
            aws_secret_access_key=config['secret_key'] or None,
            region_name=config['region'] or None,
        )
        s3_resource = session.resource('s3', endpoint_url=config['endpoint_url'] or None)
        return s3_resource.Bucket(config['bucket_name'])

    @api.model
    def _get_s3_bucket(self):
        return self._s3_bucket_from_config(self._get_s3_config())

    @api.model
    def _s3_upload_parallel(self, config, key_prefix, checksum_to_data, thread_count):
        """Upload {checksum: data} to S3 concurrently. Returns {checksum: key}
        for the uploads that succeeded; anything not in the result falls back
        to the serial upload in _file_write."""
        uploaded = {}

        def _upload(checksum, data):
            key = key_prefix + checksum[:2] + '/' + checksum
            bucket = self._s3_bucket_from_config(config)
            bucket.Object(key).put(Body=data)
            return key

        with ThreadPoolExecutor(max_workers=thread_count) as executor:
            futures = {
                executor.submit(_upload, checksum, data): checksum
                for checksum, data in checksum_to_data.items()
            }
            for future in as_completed(futures):
                checksum = futures[future]
                try:
                    uploaded[checksum] = future.result()
                except Exception:
                    _logger.exception("Failed to upload attachment content %s to S3", checksum)
        return uploaded

    @api.model
    def _s3_download_parallel(self, config, keys, thread_count):
        """Download the given S3 keys concurrently. Returns {key: data} for
        the downloads that succeeded; anything not in the result falls back
        to the serial download in _file_read."""
        downloaded = {}

        def _download(key):
            bucket = self._s3_bucket_from_config(config)
            return bucket.Object(key).get()['Body'].read()

        with ThreadPoolExecutor(max_workers=thread_count) as executor:
            futures = {executor.submit(_download, key): key for key in keys}
            for future in as_completed(futures):
                key = futures[future]
                try:
                    downloaded[key] = future.result()
                except Exception:
                    _logger.exception("Failed to download s3 key %s", key)
        return downloaded

    @api.model
    def _get_s3_key_prefix(self):
        prefix = self.env['ir.config_parameter'].sudo().get_param('s3_filestore.key_prefix')
        return prefix.strip('/') + '/' if prefix else ''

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
            return expression.AND([
                [('file_size', '>', 0)],
                [
                    '|',
                    ('db_datas', '!=', False),
                    '&', ('store_fname', '!=', False), ('store_fname', 'not like', 's3://%'),
                ],
            ])
        return super()._get_storage_domain()

    @api.model
    def _get_pending_s3_domain(self):
        return expression.AND([
            self._get_storage_domain(),
            ['&', ('type', '=', 'binary'), '|', ('res_field', '=', False), ('res_field', '!=', False)],
        ])

    @api.model
    def _get_pending_local_domain(self):
        return expression.AND([
            [('type', '=', 'binary'), ('store_fname', 'like', 's3://%')],
            ['|', ('res_field', '=', False), ('res_field', '!=', False)],
        ])

    @api.model
    def _get_cron_time_budget(self):
        limit = config['limit_time_real_cron'] or config['limit_time_real']
        if not limit or limit < 0:
            return 300
        return limit * 0.75

    @api.model
    def _get_cron_cpu_budget(self):
        limit = config['limit_time_cpu']
        if not limit or limit < 0:
            return None
        return limit * 0.75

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
            return False
        started_at = fields.Datetime.from_string(started_at)
        elapsed = (fields.Datetime.now() - started_at).total_seconds()
        return elapsed > self._get_sync_stale_timeout()

    @api.model
    def _register_stuck_pending_as_failures(self, icp, pending_ids, count_param, last_error_param):
        _logger.error(
            "S3 filestore: %d attachment(s) stuck pending sync (ids: %s), stopping this run",
            len(pending_ids), pending_ids)
        failed_count = int(icp.get_param(count_param, '0') or '0')
        icp.set_param(count_param, str(failed_count + len(pending_ids)))
        icp.set_param(last_error_param, "stuck pending, ids: %s" % (pending_ids,))

    @api.model
    def _report_sync_progress(self, prefix, slot, attach):
        icp = self.env['ir.config_parameter'].sudo()
        icp.set_param('%s.slot_%d.file_id' % (prefix, slot), str(attach.id))
        icp.set_param('%s.slot_%d.file_name' % (prefix, slot), attach.name or '')
        icp.set_param('%s.slot_%d.store_fname' % (prefix, slot), attach.store_fname or '')
        icp.set_param('%s.slot_%d.file_size' % (prefix, slot), str(attach.file_size or 0))

    @api.model
    def _clear_sync_progress_slots(self, prefix):
        icp = self.env['ir.config_parameter'].sudo()
        for slot in range(MAX_SYNC_SLOTS):
            for suffix in ('file_id', 'file_name', 'store_fname', 'file_size'):
                icp.set_param('%s.slot_%d.%s' % (prefix, slot, suffix), '')

    @api.model
    def _get_active_sync_files(self, prefix):
        icp = self.env['ir.config_parameter'].sudo()
        active_files = []
        for slot in range(MAX_SYNC_SLOTS):
            file_id = icp.get_param('%s.slot_%d.file_id' % (prefix, slot))
            if not file_id:
                continue
            active_files.append({
                'slot': slot,
                'file_id': int(file_id),
                'file_name': icp.get_param('%s.slot_%d.file_name' % (prefix, slot), ''),
                'store_fname': icp.get_param('%s.slot_%d.store_fname' % (prefix, slot), ''),
                'file_size': int(icp.get_param('%s.slot_%d.file_size' % (prefix, slot), '0') or '0'),
            })
        return active_files

    @api.model
    def _sync_batch_to_s3(self, batch_size=100):
        """Migrate up to batch_size pending attachments to S3.

        Does not commit, so tests can call it directly on the test cursor
        (mirrors _gc_file_store_unsafe vs _gc_file_store). Returns whether
        there is more work left to do.
        """
        self._check_s3_access_allowed(_("syncing"))
        icp = self.env['ir.config_parameter'].sudo()
        pending = self.search(self._get_pending_s3_domain(), limit=batch_size)
        if not pending:
            icp.set_param('s3_filestore.sync_state', 'done')
            icp.set_param('s3_filestore.sync_finished_at', fields.Datetime.now())
            return False

        thread_count = max(1, min(int(icp.get_param('s3_filestore.sync_thread_count', '4') or '4'), 16))
        config = self._get_s3_config()
        key_prefix = self._get_s3_key_prefix()
        checksum_to_data = {attach.checksum: attach.raw for attach in pending if attach.checksum}
        for index, attach in enumerate(pending):
            self._report_sync_progress('s3_filestore.sync', index % thread_count, attach)
        uploaded = self._s3_upload_parallel(config, key_prefix, checksum_to_data, thread_count)

        try:
            for attach in pending:
                try:
                    attach.with_context(s3_prefetch_uploads=uploaded).write(
                        {'raw': attach.raw, 'mimetype': attach.mimetype})
                except Exception:
                    _logger.exception("Failed to sync attachment %s to S3", attach.id)
                    failed_count = int(icp.get_param('s3_filestore.sync_failed_count', '0') or '0')
                    icp.set_param('s3_filestore.sync_failed_count', str(failed_count + 1))
                    icp.set_param('s3_filestore.sync_last_error', str(attach.id) + ': ' + repr(sys.exc_info()[1]))
        finally:
            self._clear_sync_progress_slots('s3_filestore.sync')
        return True

    @api.model
    def _cron_sync_to_s3(self, batch_size=100, time_budget=None, cpu_budget=None):
        icp = self.env['ir.config_parameter'].sudo()
        try:
            self._check_s3_access_allowed(_("syncing"))
        except UserError as exc:
            icp.set_param('s3_filestore.sync_state', 'blocked')
            icp.set_param('s3_filestore.sync_last_error', str(exc))
            self._clear_sync_progress_slots('s3_filestore.sync')
            return
        if self._storage() != 's3':
            icp.set_param('s3_filestore.sync_state', 'idle')
            return

        self._ensure_s3_cors()

        if time_budget is None:
            time_budget = self._get_cron_time_budget()
        if cpu_budget is None:
            cpu_budget = self._get_cron_cpu_budget()

        icp.set_param('s3_filestore.sync_state', 'running')
        start = time.time()
        cpu_start = self._get_process_cpu_time()
        previous_pending_ids = None

        while True:
            pending_ids = self.search(self._get_pending_s3_domain(), limit=batch_size).ids
            if pending_ids and pending_ids == previous_pending_ids:
                self._register_stuck_pending_as_failures(
                    icp, pending_ids, 's3_filestore.sync_failed_count', 's3_filestore.sync_last_error')
                break
            previous_pending_ids = pending_ids
            if not self._sync_batch_to_s3(batch_size=batch_size):
                break
            self.env.cr.commit()
            if (time.time() - start > time_budget
                    or (cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget)):
                self._refresh_s3_stats()
                self._clear_sync_progress_slots('s3_filestore.sync')
                self.env.cr.commit()
                self.env.ref('s3_filestore.ir_cron_sync_to_s3')._trigger()
                return
        self._refresh_s3_stats()
        self.env.cr.commit()

    @api.model
    def _sync_batch_from_s3(self, batch_size=100):
        """Migrate up to batch_size attachments still stored on S3 back to local disk.

        Does not commit, so tests can call it directly on the test cursor
        (mirrors _sync_batch_to_s3). Returns whether there is more work left to do.
        """
        self._check_s3_access_allowed(_("syncing"))
        icp = self.env['ir.config_parameter'].sudo()
        pending = self.search(self._get_pending_local_domain(), limit=batch_size)
        if not pending:
            icp.set_param('s3_filestore.sync_back_state', 'done')
            icp.set_param('s3_filestore.sync_back_finished_at', fields.Datetime.now())
            return False

        thread_count = max(1, min(int(icp.get_param('s3_filestore.sync_thread_count', '4') or '4'), 16))
        config = self._get_s3_config()
        keys = {attach.store_fname[len(S3_MARKER):] for attach in pending if attach.store_fname}
        for index, attach in enumerate(pending):
            self._report_sync_progress('s3_filestore.sync_back', index % thread_count, attach)
        downloaded = self._s3_download_parallel(config, keys, thread_count)

        try:
            for attach in pending:
                attach = attach.with_context(s3_prefetch_downloads=downloaded)
                try:
                    attach.write({'raw': attach.raw, 'mimetype': attach.mimetype})
                except Exception:
                    _logger.exception("Failed to sync attachment %s back from S3", attach.id)
                    failed_count = int(icp.get_param('s3_filestore.sync_back_failed_count', '0') or '0')
                    icp.set_param('s3_filestore.sync_back_failed_count', str(failed_count + 1))
                    icp.set_param('s3_filestore.sync_back_last_error', str(attach.id) + ': ' + repr(sys.exc_info()[1]))
        finally:
            self._clear_sync_progress_slots('s3_filestore.sync_back')
        return True

    @api.model
    def _cron_sync_from_s3(self, batch_size=100, time_budget=None, cpu_budget=None):
        icp = self.env['ir.config_parameter'].sudo()
        try:
            self._check_s3_access_allowed(_("syncing"))
        except UserError as exc:
            icp.set_param('s3_filestore.sync_back_state', 'blocked')
            icp.set_param('s3_filestore.sync_back_last_error', str(exc))
            self._clear_sync_progress_slots('s3_filestore.sync_back')
            return
        if self._storage() == 's3':
            icp.set_param('s3_filestore.sync_back_state', 'idle')
            return

        if time_budget is None:
            time_budget = self._get_cron_time_budget()
        if cpu_budget is None:
            cpu_budget = self._get_cron_cpu_budget()

        icp.set_param('s3_filestore.sync_back_state', 'running')
        start = time.time()
        cpu_start = self._get_process_cpu_time()
        previous_pending_ids = None

        while True:
            pending_ids = self.search(self._get_pending_local_domain(), limit=batch_size).ids
            if pending_ids and pending_ids == previous_pending_ids:
                self._register_stuck_pending_as_failures(
                    icp, pending_ids, 's3_filestore.sync_back_failed_count', 's3_filestore.sync_back_last_error')
                break
            previous_pending_ids = pending_ids
            if not self._sync_batch_from_s3(batch_size=batch_size):
                break
            self.env.cr.commit()
            if (time.time() - start > time_budget
                    or (cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget)):
                self._refresh_s3_stats()
                self._clear_sync_progress_slots('s3_filestore.sync_back')
                self.env.cr.commit()
                self.env.ref('s3_filestore.ir_cron_sync_from_s3')._trigger()
                return
        self._refresh_s3_stats()
        self.env.cr.commit()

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
                    WHERE type = 'binary' AND file_size > 0 AND (
                        db_datas IS NOT NULL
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
            'stats_computed_at': icp.get_param('s3_filestore.stats_computed_at') or False,
            'sync_state': icp.get_param('s3_filestore.sync_state', 'idle'),
            'sync_started_at': icp.get_param('s3_filestore.sync_started_at') or False,
            'sync_finished_at': icp.get_param('s3_filestore.sync_finished_at') or False,
            'sync_failed_count': int(icp.get_param('s3_filestore.sync_failed_count', '0') or '0'),
            'sync_last_error': icp.get_param('s3_filestore.sync_last_error', ''),
            'sync_back_state': icp.get_param('s3_filestore.sync_back_state', 'idle'),
            'sync_back_started_at': icp.get_param('s3_filestore.sync_back_started_at') or False,
            'sync_back_finished_at': icp.get_param('s3_filestore.sync_back_finished_at') or False,
            'sync_back_failed_count': int(icp.get_param('s3_filestore.sync_back_failed_count', '0') or '0'),
            'sync_back_last_error': icp.get_param('s3_filestore.sync_back_last_error', ''),
            'is_neutralized': bool(icp.get_param('database.is_neutralized')),
            'sync_active_files': self._get_active_sync_files('s3_filestore.sync'),
            'sync_back_active_files': self._get_active_sync_files('s3_filestore.sync_back'),
        }

    @api.model
    def trigger_s3_sync(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("You are not allowed to access the S3 filestore dashboard."))
        self._check_s3_access_allowed(_("syncing"))
        icp = self.env['ir.config_parameter'].sudo()
        if (icp.get_param('s3_filestore.sync_state') == 'running'
                and not self._is_sync_stale('s3_filestore.sync_started_at')):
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
                "Cannot sync back to local storage while the storage backend is still set to S3. "
                "Switch the storage backend away from S3 first."
            ))
        icp = self.env['ir.config_parameter'].sudo()
        if (icp.get_param('s3_filestore.sync_back_state') == 'running'
                and not self._is_sync_stale('s3_filestore.sync_back_started_at')):
            return {'already_running': True}
        icp.set_param('s3_filestore.sync_back_state', 'running')
        icp.set_param('s3_filestore.sync_back_started_at', fields.Datetime.now())
        icp.set_param('s3_filestore.sync_back_failed_count', '0')
        icp.set_param('s3_filestore.sync_back_last_error', '')
        self.env.ref('s3_filestore.ir_cron_sync_from_s3')._trigger()
        return {'already_running': False}

    @api.model
    def _file_read(self, fname):
        if not fname.startswith(S3_MARKER):
            return super()._file_read(fname)

        assert isinstance(self, IrAttachment)
        key = fname[len(S3_MARKER):]
        prefetched = self.env.context.get('s3_prefetch_downloads')
        if prefetched and key in prefetched:
            return prefetched[key]
        bucket = self._get_s3_bucket()
        try:
            return bucket.Object(key).get()['Body'].read()
        except ClientError:
            _logger.exception("_file_read reading s3 key %s", key)
            raise

    @api.model
    def _file_write(self, bin_value, checksum):
        if self._storage() != 's3':
            return super()._file_write(bin_value, checksum)
        self._check_s3_access_allowed(_("uploading"))

        assert isinstance(self, IrAttachment)
        key = self._get_s3_key_prefix() + checksum[:2] + '/' + checksum
        prefetched = self.env.context.get('s3_prefetch_uploads')
        if prefetched and checksum in prefetched:
            return S3_MARKER + prefetched[checksum]
        bucket = self._get_s3_bucket()
        bucket.Object(key).put(Body=bin_value)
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
        self._check_s3_access_allowed(_("deleting"))

        assert isinstance(self, IrAttachment)
        key = fname[len(S3_MARKER):]
        # The caller (_set_attachment_data) just wrote this record's new
        # store_fname but hasn't flushed it yet, so an unflushed refcount
        # query here would still see the old value and never garbage-collect it.
        self.flush_model(['store_fname'])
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

        if self.res_model == 'ir.ui.view' and not self.res_id:
            # Compiled asset bundles (web.assets_*.min.css/js) contain
            # root-relative url() references (fonts, images) that must
            # resolve against this server's origin. Redirecting to a
            # presigned S3 URL changes the effective base origin and
            # breaks those references (e.g. odoo_ui_icons fonts 400 on R2).
            # Stream the bytes through Odoo instead of redirecting.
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
