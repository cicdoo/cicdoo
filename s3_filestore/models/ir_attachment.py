import concurrent.futures
import io
import logging
import os
import re
import resource
import sys
import threading
import time
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import psycopg2
from werkzeug.exceptions import NotFound
from werkzeug.http import dump_options_header
from werkzeug.urls import url_quote

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.http import STATIC_CACHE_LONG, Stream, request
from odoo.osv import expression
from odoo.sql_db import db_connect
from odoo.tools import config, human_size, split_every, str2bool
from odoo.tools.mimetypes import guess_mimetype
from odoo.tools.sql import SQL

_logger = logging.getLogger(__name__)

try:
    import boto3
    from boto3.s3.transfer import TransferConfig
    from botocore.config import Config as BotoConfig
    from botocore.exceptions import ClientError
except ImportError:
    boto3 = None
    TransferConfig = None
    BotoConfig = None

    class ClientError(Exception):
        pass
    _logger.warning("boto3 is not installed, S3 filestore storage will not be available")

S3_MARKER = 's3://'
# Context key carrying a threading.Event; _sync_ids() stops before starting
# the next attachment once it is set (a chunk that outlived its timeout).
SYNC_CANCEL_KEY = 's3_sync_cancel'



MAX_SYNC_SLOTS = 8  # matches the _get_sync_concurrency() ceiling
SYNC_BATCH_SIZE = 100
# Defaults/ceiling for s3_filestore.read_concurrency (_get_read_concurrency()).
# Higher than the sync concurrency ceiling: a failed read simply fails and
# reraises for its own key, it cannot cascade into another row's write the way
# a sync relocation can, so there is no serialization hazard to bound against.
DEFAULT_READ_CONCURRENCY = 16
MAX_READ_CONCURRENCY = 32
# Keys per reconciliation merge window. ListObjects caps a request at 1000, so
# this is ~10 requests per side per window.
RECONCILE_BATCH_SIZE = 10000
# Offending keys kept verbatim in the sample params. A counter alone is not
# actionable: an admin who sees "789 missing" and nothing else has to write the
# query the cron just ran.
RECONCILE_SAMPLE_SIZE = 20
# head_object confirmations per cron slice. Confirmation only runs on
# candidates, which is nothing at all on a healthy database.
RECONCILE_VERIFY_LIMIT = 1000
_ASSET_BUNDLE_MIMETYPES = ('text/css', 'application/javascript')

S3_PRESIGNED_EXPIRES_IN = 300
# Never let a shared cache hold a presigned redirect past the signature's own
# lifetime, or visitors get SignatureExpired from the bucket. Same margin as
# core's cloud_storage addon.
S3_PRESIGNED_MAX_AGE = S3_PRESIGNED_EXPIRES_IN - 10
# /web/image/<xmlid> carries no cache buster, so a long max-age would strand
# clients on a stale content-addressed key. Requests that do carry unique= still
# get STATIC_CACHE_LONG + immutable from the controller kwargs.
DEFAULT_PUBLIC_REDIRECT_MAX_AGE = 300

# The generic mimetype core falls back to when it has nothing better; carries no
# information, so never let it outrank a sniff.
GENERIC_MIMETYPE = 'application/octet-stream'
# Codes S3/R2 use for "the object is not there". A dangling s3:// pointer is a
# filestore integrity problem, not a repair error, and must not poison the run.
_S3_MISSING_ERROR_CODES = frozenset(('404', 'NoSuchKey', 'NotFound'))
# Preview-image field names Kanban cards, Gantt row thumbnails (web_gantt's
# `thumbnails=` view attribute) and the avatar_user widget request --
# image.mixin/avatar.mixin's *_128/*_256 sizes. Deliberately excludes
# image_512/1024/1920 (full form-view images) and every non-image
# attachment: forcing the public/CDN branch here can only ever expose a
# low-res thumbnail, never a private document or a full-resolution image.
_S3_PUBLIC_CDN_FORCED_FIELDS = frozenset(('image_128', 'image_256', 'avatar_128', 'avatar_256'))
# guess_mimetype() only fingerprints a header. Enough for the text formats that
# need a body (SVG needs to reach '/svg'), far short of a whole object.
S3_SNIFF_BYTES = 64 * 1024
# Single-part copy_object ceiling; a larger object needs a multipart copy, which
# is not worth carrying for a metadata-only rewrite.
S3_MAX_SINGLE_PART_COPY = 5 * 1024 ** 3
# Same ceiling as S3_MAX_SINGLE_PART_COPY, but for the upload path: anything
# at or above this must go through a multipart upload instead of a single
# PutObject/UploadPart call.
S3_MULTIPART_THRESHOLD = S3_MAX_SINGLE_PART_COPY
# Content-Types that carry no information, so never let one outrank a sniff.
_UNINFORMATIVE_MIMETYPES = frozenset((GENERIC_MIMETYPE, 'text/plain'))
# Keys are the sha1 of their own content, so the bytes at a key can never
# change. Private attachments are still gated by the presigned signature: a
# shared cache can only replay a stored response to someone already holding the
# same signed URL.
DEFAULT_OBJECT_CACHE_CONTROL = 'public, max-age=31536000, immutable'
# An S3 key as _get_s3_key() builds it, minus the configurable prefix: the
# first two characters of the sha1 as a shard, then the sha1 itself.
_S3_KEY_RE = re.compile(r'^[0-9a-f]{2}/[0-9a-f]{40}$')


def _s3_error_code(exc):
    """The S3/botocore error code for ``exc``, or None if it isn't one."""
    response = getattr(exc, 'response', None)
    if not isinstance(response, dict):
        return None
    return response.get('Error', {}).get('Code')


def _content_disposition(download_name, as_attachment=True):
    """Build a Content-Disposition value for ``download_name``.

    Mirrors odoo/tools/_vendor/send_file.py so a redirect to the bucket names
    the file exactly the way streaming it through Odoo would, RFC 5987
    ``filename*`` fallback included.
    """
    try:
        download_name.encode('ascii')
    except UnicodeEncodeError:
        simple = unicodedata.normalize('NFKD', download_name)
        simple = simple.encode('ascii', 'ignore').decode('ascii')
        names = {'filename': simple, 'filename*': f"UTF-8''{url_quote(download_name, safe='')}"}
    else:
        names = {'filename': download_name}
    return dump_options_header('attachment' if as_attachment else 'inline', names)


class S3RedirectStream(Stream):
    """Stream that redirects to S3 while honouring the cache kwargs the web
    controllers compute.

    ``Stream.get_response()`` returns early for ``type == 'url'`` streams and
    never looks at ``send_file_kwargs``, so the ``unique=`` / ``nocache=``
    handling in web/controllers/binary.py is silently dropped and whatever
    ``max_age`` the stream was built with wins unconditionally.
    """

    # When set, caps max_age and forbids `immutable` (presigned URLs expire).
    max_age_cap = None
    # Callable(**response_params) -> presigned URL. Set when the stream can be
    # re-signed to carry a per-request Content-Disposition.
    presign = None

    def get_response(self, as_attachment=None, immutable=None,
                     content_security_policy="default-src 'none'",
                     **send_file_kwargs):
        if self.type != 'url':
            return super().get_response(
                as_attachment=as_attachment, immutable=immutable,
                content_security_policy=content_security_policy,
                **send_file_kwargs)

        if as_attachment is None:
            as_attachment = self.as_attachment
        if as_attachment and self.presign and self.download_name:
            # The object is content-addressed and shared by every attachment
            # with the same bytes, so the filename cannot live on it. Re-sign
            # with the name this particular attachment carries. A CDN URL can't
            # do this, hence the switch to a presigned one -- which expires, so
            # the caching rules below have to tighten with it.
            try:
                self.url = self.presign(
                    ResponseContentDisposition=_content_disposition(
                        self.download_name, as_attachment=True),
                    **({'ResponseContentType': self.mimetype} if self.mimetype else {}),
                )
            except ClientError:
                # Serving the file under the wrong name beats a 500. Only the
                # filename is lost; the URL already on the stream still works.
                _logger.info(
                    "Could not presign a download URL for %s", self.download_name, exc_info=True)
            else:
                self.max_age_cap = S3_PRESIGNED_MAX_AGE

        if immutable is None:
            immutable = self.immutable
        # Mirrors core: an explicit kwarg wins even when it is None (nocache).
        if 'max_age' in send_file_kwargs:
            max_age = send_file_kwargs['max_age']
        else:
            max_age = STATIC_CACHE_LONG if immutable else self.max_age
        if self.max_age_cap is not None:
            immutable = False
            if max_age is None or max_age > self.max_age_cap:
                max_age = self.max_age_cap

        # Always 302, never core's 301: a permanent redirect with no
        # Cache-Control is worse than the over-caching being fixed here.
        res = request.redirect(self.url, code=302, local=False)
        # _to_http_stream() answers script fetch() differently from <img>.
        res.headers.add('Vary', 'Sec-Fetch-Mode')
        cc = res.cache_control
        if max_age and max_age > 0:
            cc.max_age = max_age
            # Core emits a bare max-age here. Be explicit instead, so a shared
            # cache never stores a redirect carrying a presigned URL.
            if self.public:
                cc.public = True
            else:
                cc.private = True
            if immutable:
                cc['immutable'] = None
        else:
            cc.no_cache = True
            cc.max_age = 0
            if not self.public:
                cc.private = True
        return res


class S3DataStream(Stream):
    """Data stream whose response varies on ``Sec-Fetch-Mode``, so a cache
    never replays it to (or a redirect from) the other kind of request."""

    def get_response(self, *args, **kwargs):
        res = super().get_response(*args, **kwargs)
        res.headers.add('Vary', 'Sec-Fetch-Mode')
        return res


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    # Context every relocation runs under. Moving bytes between storages is not
    # a content change and must not look like one.
    #
    # write({'raw': ...}) goes through core's _set_attachment_data(), whose
    # _get_datas_related_values() always puts `checksum` in the write vals --
    # even when the value is byte-identical -- so the ORM marks checksum
    # modified. documents.document.checksum is related to it, and that model's
    # stored, attachment-backed `thumbnail` @api.depends on checksum, so every
    # synced attachment backing a document forced a thumbnail recompute. For
    # application/pdf and image/webp that recompute assigns a falsy value, and a
    # falsy write to an attachment=True Binary reaches atts.unlink(): computing
    # a thumbnail deletes ir_attachment rows. Those deletes land outside the
    # worker's own id stripe, so two workers can hit the same row, and under
    # Odoo's REPEATABLE READ cursors that is precisely
    # "could not serialize access due to concurrent update".
    #
    # no_document is core documents' own escape hatch for exactly this
    # (ee/documents/models/documents_document.py), and it removes the thumbnail
    # churn and the redundant _index() CPU along with the deletes.
    # tracking_disable keeps a storage move out of every chatter it would
    # otherwise post to.
    _SYNC_CONTEXT = {'no_document': True, 'tracking_disable': True}

    @api.model
    def _storage(self):
        if self.env['ir.config_parameter'].sudo().get_param('database.is_neutralized'):
            return 'file'
        return super()._storage()

    @api.model
    def _get_s3_bucket(self):
        """The configured bucket, one boto3 session per cursor.

        Called from _file_read/_file_write/_file_delete, i.e. once per
        attachment inside the sync loop -- constructing a fresh
        boto3.session.Session and S3 resource every time turns a single cron
        tick into hundreds of needless client setups. cr.cache is exactly the
        right lifetime for it: a new cursor backs every cron invocation and
        every concurrent chunk-worker thread (_run_sync_chunk opens its own
        via db_connect(...).cursor()), and it is cleared when the cursor
        closes, so a config change always starts from a fresh cursor/env on
        the next tick rather than serving a stale bucket.
        """
        cached = self.env.cr.cache.get('s3_filestore_bucket')
        if cached is not None:
            return cached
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
        def _int_param(name, default):
            try:
                value = int(icp.get_param('s3_filestore.' + name) or default)
            except (TypeError, ValueError):
                return default
            return value if value > 0 else default

        client_config = BotoConfig(
            connect_timeout=_int_param('connect_timeout', 10),
            read_timeout=_int_param('read_timeout', 60),
            retries={'max_attempts': _int_param('max_retries', 5), 'mode': 'standard'},
        )
        s3_resource = session.resource(
            's3', endpoint_url=endpoint_url or None, config=client_config)
        bucket = s3_resource.Bucket(bucket_name)
        self.env.cr.cache['s3_filestore_bucket'] = bucket
        return bucket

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
    def _get_s3_presigned_url(self, key, **response_params):
        """Presigned GET for ``key``.

        ``response_params`` are the ``Response*`` overrides S3 applies to the
        signed request (ResponseContentDisposition, ResponseContentType); they
        are the only way to give a shared content-addressed object a
        per-attachment filename.
        """
        bucket = self._get_s3_bucket()
        return bucket.meta.client.generate_presigned_url(
            'get_object',
            Params={'Bucket': bucket.name, 'Key': key, **response_params},
            ExpiresIn=S3_PRESIGNED_EXPIRES_IN,
        )

    @api.model
    def _get_s3_public_url(self, key):
        icp = self.env['ir.config_parameter'].sudo()
        base = icp.get_param('s3_filestore.public_url')
        if not base:
            return None
        return base.rstrip('/') + '/' + key

    def _s3_public_cdn_forced(self):
        """Whether this S3-backed attachment should be served via the public/CDN
        base URL regardless of its own `public` flag.

        Scoped to _S3_PUBLIC_CDN_FORCED_FIELDS -- the Kanban-card/Gantt-thumbnail/
        avatar_user-widget preview sizes -- rather than every attachment, so
        enabling this can never turn a private document or full-resolution image
        into a permanent unsigned link, only these small previews. Also a no-op
        unless `s3_filestore.public_url` is configured -- callers still fall
        back to presigned when it isn't.
        """
        if self.res_field not in _S3_PUBLIC_CDN_FORCED_FIELDS:
            return False
        icp = self.env['ir.config_parameter'].sudo()
        return str2bool(icp.get_param('s3_filestore.public_cdn_all_attachments'), False)

    s3_filestore_url = fields.Char(
        string="S3 URL", compute='_compute_s3_filestore_url', groups='base.group_system')

    s3_synced = fields.Boolean(
        string="Synced to S3", compute='_compute_s3_synced', store=True, index=True,
        groups='base.group_system')

    @api.depends('store_fname')
    def _compute_s3_synced(self):
        for attach in self:
            attach.s3_synced = bool(attach.store_fname and attach.store_fname.startswith(S3_MARKER))

    @api.depends('store_fname', 'public')
    def _compute_s3_filestore_url(self):
        s3_records = self.filtered(lambda a: a.store_fname and a.store_fname.startswith(S3_MARKER))
        (self - s3_records).s3_filestore_url = False
        for attach in s3_records:
            key = attach.store_fname[len(S3_MARKER):]
            url = (attach.public or attach._s3_public_cdn_forced()) and attach._get_s3_public_url(key)
            if not url:
                try:
                    url = attach._get_s3_presigned_url(key)
                except (UserError, ClientError):
                    _logger.info(
                        "Could not build an S3 link for attachment %s", attach.id, exc_info=True)
                    url = False
            attach.s3_filestore_url = url

    def action_open_s3_url(self):
        self.ensure_one()
        if not self.s3_filestore_url:
            raise UserError(_("This attachment is not stored on S3."))
        return {
            'type': 'ir.actions.act_url',
            'url': self.s3_filestore_url,
            'target': 'new',
        }

    @api.model
    def _find_by_s3_public_url(self, url):
        """The attachment whose S3 object ``url`` addresses, or an empty recordset.

        Matches only URLs under the configured ``s3_filestore.public_url`` base
        whose path is a content-addressed key this module would have produced,
        so an arbitrary remote URL still takes the normal download path.

        sudo() because the rows this matters for are ``res_field``-backed binary
        fields (website.logo, editor images), which the ORM hides by default --
        and ir.attachment forces ``res_field = False`` into every search domain
        unless it is given an explicit clause for it, hence the '|' below. This
        grants no new visibility: the bytes are already served, unauthenticated,
        at the very URL being resolved.
        """
        if not url:
            return self.browse()
        base = self.env['ir.config_parameter'].sudo().get_param('s3_filestore.public_url')
        if not base:
            return self.browse()

        base_split = urlsplit(base.rstrip('/'))
        url_split = urlsplit(url)
        if (url_split.scheme, url_split.netloc) != (base_split.scheme, base_split.netloc):
            return self.browse()

        path = url_split.path
        base_path = base_split.path.rstrip('/')
        if base_path:
            if not path.startswith(base_path + '/'):
                return self.browse()
            path = path[len(base_path):]

        key = path.lstrip('/')
        prefix = self._get_s3_key_prefix()
        if prefix and not key.startswith(prefix):
            return self.browse()
        if not _S3_KEY_RE.match(key[len(prefix):]):
            return self.browse()

        # Restrict to public attachments: public_url is only ever emitted for
        # public objects, so a legitimately-referenced public URL always
        # resolves to a public row. Without this clause the sudo()+res_field
        # bypass would resolve ANY attachment by its (content-addressed) key.
        return self.sudo().search(
            [('store_fname', '=', S3_MARKER + key),
             ('public', '=', True),
             '|', ('res_field', '=', False), ('res_field', '!=', False)],
            limit=1)

    @api.model
    def _get_s3_redirect_max_age(self):
        """How long a public S3 redirect may be cached when the request carries
        no ``unique=``. With ``unique`` the controllers pass immutable +
        STATIC_CACHE_LONG explicitly and that still wins.
        """
        icp = self.env['ir.config_parameter'].sudo()
        value = icp.get_param('s3_filestore.public_max_age')
        try:
            return int(value) if value else DEFAULT_PUBLIC_REDIRECT_MAX_AGE
        except ValueError:
            _logger.warning(
                "Invalid s3_filestore.public_max_age %r, falling back to %s",
                value, DEFAULT_PUBLIC_REDIRECT_MAX_AGE)
            return DEFAULT_PUBLIC_REDIRECT_MAX_AGE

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
        # Content-Type is what the website editor actually reads back:
        # getFetchedMimetype() and isImageCorsProtected()
        # (html_editor/static/src/utils/image.js) both issue
        # fetch(src, {method: 'HEAD'}) and then read content-type off the
        # response. With HEAD not allowed and Content-Type not exposed, the
        # preflight is refused, mimetype detection fails for every S3-backed
        # image, and isImageCorsProtected() answers true for all of them --
        # which is what breaks canvas-based crop/shape/WebP conversion.
        required_expose = {
            'ETag', 'Content-Length', 'Content-Range', 'Accept-Ranges', 'Content-Type'}
        required_methods = {'GET', 'HEAD'}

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
                # Widen an existing GET-only rule rather than leaving it alone:
                # a bucket configured by an older version of this module already
                # has one, so only patching origins/headers would leave HEAD
                # refused forever.
                rule['AllowedMethods'] = sorted(methods | required_methods)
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
                'AllowedMethods': sorted(required_methods),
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
    def _pending_s3_sql(self, alias):
        """"Still to be moved to S3", as SQL, for one row of ``alias``.

        The single definition shared by _get_storage_domain()'s s3 branch and
        _refresh_s3_stats()'s classification pass. The dashboard and the sync
        cron have to agree on what "pending" means, and the only way to
        guarantee that is for there to be one definition of it. They had
        already drifted: the domain rendered ('store_fname', '!=', False) as
        ``store_fname NOT IN ('')``, which excludes the empty string, while
        the stats SQL wrote ``store_fname IS NOT NULL``, which keeps it.

        The sharing goes domain-from-SQL rather than the reverse because the
        stats query cannot afford the ORM: it classifies every binary row in
        one sequential scan.

        ``octet_length(...) > 0`` already implies NOT NULL, so a separate
        db_datas emptiness leaf is subsumed. The store_fname branch
        deliberately carries no readability guard: whether the local file
        behind a pointer still exists is a property of the disk, not of a
        column, so SQL cannot test it. That case is caught at sync time by
        _unreadable_payload_error() instead, which leaves the row alone rather
        than overwriting the pointer with nothing.
        """
        return SQL(
            "(octet_length(%(datas)s) > 0 OR (%(fname)s IS NOT NULL AND %(fname)s <> ''"
            " AND %(fname)s NOT LIKE %(marker)s))",
            datas=SQL.identifier(alias, 'db_datas'),
            fname=SQL.identifier(alias, 'store_fname'),
            marker=S3_MARKER + '%',
        )

    @api.model
    def _get_storage_domain(self):
        """18.0 has no ``odoo.fields.Domain``, so real 19.0's
        ``Domain.custom(to_sql=...)`` predicate (the same ``octet_length(...)
        > 0`` test as ``_pending_s3_sql()``) cannot be expressed as an ORM
        domain leaf here.

        A raw-SQL-resolved-to-``('id', 'in', ids)`` domain was tried and
        reverted: unlike a lazy ``Domain.custom()`` leaf, it freezes the
        matching id set at the moment this method runs rather than re-testing
        each row's current state every time the domain is actually searched
        -- so a caller that builds the domain once and reuses it across a
        loop (this module's own sync crons do exactly that, deliberately,
        for _exclude_ids()) stops converging, because the frozen id set
        never shrinks as rows get migrated. Fall back to the coarser
        ``file_size > 0`` proxy instead: a real ORM leaf, re-evaluated fresh
        by postgres on every search. It cannot catch a stale non-zero
        file_size left over a since-emptied db_datas (a row corrupted by
        something bypassing the ORM, not by normal operation) the way
        ``_pending_s3_sql()``'s own precise check can -- documented as a
        known gap, not silently dropped.
        """
        if self._storage() == 's3':
            return [
                '|',
                '&', ('db_datas', '!=', False), ('file_size', '>', 0),
                '&', ('store_fname', '!=', False), ('store_fname', 'not like', 's3://%'),
            ]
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
    def _exclude_ids(self, domain, excluded_ids):
        """``domain`` narrowed to exclude ``excluded_ids``.

        Rows that cannot converge are held out for the rest of the run so the
        batch window moves past them, instead of re-selecting the same head of
        the id range every pass. Deliberately per-run and never persisted: a row
        whose payload becomes readable again -- a restored filestore, a
        transient S3 outage -- is retried on the next run.
        """
        if not excluded_ids:
            return domain
        return expression.AND([domain, [('id', 'not in', sorted(excluded_ids))]])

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
    def _unreadable_payload_error(self, attach, data):
        """Why ``data`` must not be written back over ``attach``, or None.

        An empty read of a row that claims to hold content is a filestore
        integrity problem, not a result. Writing it back costs no bytes -- the
        content was already unreadable -- but it destroys the diagnostic record.
        Before the rewrite the row says "this attachment is file ab/ab7e67..,
        9168 bytes": a dangling pointer naming exactly which file went missing,
        matchable against a backup. After it, the row is an anonymous empty
        attachment indistinguishable from a field that was never populated, its
        checksum reset to the sha1 of empty. A filestore integrity problem is
        silently converted into apparent normality.
        """
        if data:
            return None
        if attach.store_fname:
            return (
                "source payload is unreadable: store_fname %r claims %s bytes but read "
                "empty; left untouched so the dangling pointer stays diagnosable"
                % (attach.store_fname, attach.file_size))
        if attach.file_size:
            return (
                "source payload is unreadable: file_size is %s but the payload read "
                "empty; left untouched" % (attach.file_size,))
        return None

    @api.model
    def _sync_ids(self, env, ids, on_progress=None, direction="to S3"):
        """Relocate the given attachment ids using env's cursor.

        Returns ``(failures, skipped_ids)``. ``failures`` is a list of
        ``(id, error)``; ``skipped_ids`` are the rows deliberately left
        untouched because their source could not be read. Skipped rows are
        reported as failures too, but are handed back separately so the caller
        can stop re-selecting them: they can never leave the pending set, and
        re-reading them every pass is what turns a handful of broken rows into
        a migration that never finishes.

        A row that raises is left exactly as it was found: each attachment is
        written inside its own savepoint, so a failed relocation cannot commit
        a pointer to storage that was never written. It stays pending and is
        retried, rather than becoming a permanent dangling reference.
        """
        failures = []
        skipped = []
        attachments = env['ir.attachment'].with_context(
            **self._SYNC_CONTEXT, s3_defer_delete=True)
        cancel = env.context.get(SYNC_CANCEL_KEY)
        for attach in attachments.browse(ids):
            if cancel is not None and cancel.is_set():
                _logger.warning("S3 filestore: sync chunk cancelled after its timeout; "
                                "remaining attachments left pending")
                break
            # browse(ids) scopes prefetch to the whole batch, and a singleton
            # iterated out of it inherits that scope rather than narrowing it.
            # The first field access below would then compute/fetch every
            # pending attachment's payload (raw and its db_datas dependency)
            # in one shot, holding the whole batch in env.cache before a
            # single byte is uploaded. Pin this row's own id as its prefetch
            # set so only one payload is ever resident at a time.
            attach = attach.with_prefetch()
            if on_progress is not None:
                on_progress(attach)
            old_fname = attach.store_fname
            try:
                data = attach.raw
                error = self._unreadable_payload_error(attach, data)
                if error:
                    _logger.error("Not syncing attachment %s %s: %s", attach.id, direction, error)
                    failures.append((attach.id, error))
                    skipped.append(attach.id)
                    continue
                # One savepoint per attachment. Core writes store_fname --
                # already carrying the s3:// marker from _get_path() -- and
                # *flushes* it before it uploads, so between the flush and a
                # failed put() the row already claims an object that does not
                # exist, while the copy it used to name is on the GC
                # checklist. The caller commits per chunk, which would make
                # that claim permanent: this is how 789 attachments were lost.
                #
                # cr.savepoint()'s default flush=True is load-bearing, not
                # incidental. The entry flush drains what is already pending
                # so a rollback can only undo this attachment, and
                # _FlushingSavepoint.rollback() runs cr.clear() ->
                # Transaction.clear(), which invalidates the ORM cache for us
                # -- an explicit invalidate_all() here would be redundant and
                # would force an unrelated flush straight after a rollback.
                #
                # on_progress stays outside: its set_param writes are flushed
                # before SAVEPOINT is issued, so the slot naming the row that
                # failed survives the rollback.
                with env.cr.savepoint():
                    attach.write({'raw': data, 'mimetype': attach.mimetype})
                self._reclaim_old_s3_object(env, old_fname, attach)
            except Exception:
                _logger.exception("Failed to sync attachment %s %s", attach.id, direction)
                failures.append((attach.id, repr(sys.exc_info()[1])))
            finally:
                # write()'s own modified() call invalidates both on the
                # success path (via the db_datas=False it puts in vals for
                # non-db storage), but that is incidental to what happens to
                # be written, not a guarantee of this loop -- and the skip
                # path never reaches write() at all. Make "at most one
                # payload resident at a time" explicit instead of relying on
                # it.
                attach.invalidate_recordset(['raw', 'db_datas'])
        return failures, skipped

    @api.model
    def _sync_ids_to_s3(self, env, ids, on_progress=None):
        """Migrate the given attachment ids to S3. See _sync_ids()."""
        return self._sync_ids(env, ids, on_progress=on_progress, direction="to S3")

    @api.model
    def _sync_ids_from_s3(self, env, ids, on_progress=None):
        """Migrate the given attachment ids back to local disk. See _sync_ids()."""
        return self._sync_ids(env, ids, on_progress=on_progress, direction="back from S3")

    @api.model
    def _run_sync_chunk(self, dbname, uid, context, ids, slot, prefix, method):
        """Relocate one chunk on its own connection. Returns ``(failures, skipped)``.

        Each chunk needs its own cursor: a psycopg2 cursor is not shareable
        between threads, and progress reporting writes to ir.config_parameter.

        The commit is inside the try on purpose. Chunks are built by striping
        ids, which makes their *input* sets disjoint but not their *write* sets
        -- relocating attachment X can delete an unrelated attachment Y (the
        thumbnail row of X's document), and Y may be another chunk's input or
        another chunk's collateral delete. Nothing serialises access to Y, so
        under REPEATABLE READ two chunks can collide, and the collision
        surfaces at flush/commit time rather than at the write that caused it
        -- outside the per-attachment try in _sync_ids(). Catching it here
        turns it into retryable failures for this chunk instead of an exception
        that escapes the worker and aborts the entire run.

        Since _sync_ids() wraps each attachment in a savepoint, a collision
        raised by the write itself is now recoverable there (ROLLBACK TO
        SAVEPOINT clears the aborted state) and is recorded as a one-row
        failure. What reaches this handler is the collision that surfaces at
        flush or commit, outside any savepoint, which still takes the whole
        chunk down.
        """
        try:
            with db_connect(dbname).cursor() as cr:
                env = api.Environment(cr, uid, context)
                on_progress = lambda attach: env['ir.attachment']._report_sync_progress(
                    prefix, slot, attach)
                failures, skipped = getattr(env['ir.attachment'], method)(
                    env, ids, on_progress=on_progress)
                cr.commit()
        except psycopg2.errors.SerializationFailure as e:
            # The chunk's transaction rolled back whole, so none of these ids
            # moved; they stay pending and the next pass picks them up again.
            _logger.warning(
                "S3 filestore: sync slot %s hit a serialization failure, rolling back "
                "its chunk of %d attachment(s); they stay pending and are retried",
                slot, len(ids), exc_info=True)
            return [(attach_id, repr(e)) for attach_id in ids], []
        return failures, skipped

    @api.model
    def _sync_chunk_to_s3_worker(self, dbname, uid, context, ids, slot):
        return self._run_sync_chunk(
            dbname, uid, context, ids, slot, 's3_filestore.sync', '_sync_ids_to_s3')

    @api.model
    def _sync_chunk_from_s3_worker(self, dbname, uid, context, ids, slot):
        return self._run_sync_chunk(
            dbname, uid, context, ids, slot, 's3_filestore.sync_back', '_sync_ids_from_s3')

    @api.model
    def _get_sync_chunk_timeout(self):
        """Ceiling, in seconds, on waiting for one sync chunk to finish.

        SKIP LOCKED makes lock contention on the ir_cron row invisible by
        design: a chunk worker that hangs (a boto3 call with no socket
        timeout, a genuine DB lock wait) must not be waited on forever by the
        cron job thread, or the ir_cron row for this cron is held for good and
        every later tick just skips it -- silently, with nothing to log or
        page anyone. Bounding the wait here guarantees the cron call returns
        and the row is released even when a worker never does.
        """
        icp = self.env['ir.config_parameter'].sudo()
        try:
            return int(icp.get_param('s3_filestore.sync_chunk_timeout', '900') or '900')
        except ValueError:
            return 900

    @api.model
    def _dispatch_sync_chunks(self, pending_ids, concurrency, worker):
        """Relocate one batch across ``concurrency`` chunks. Returns ``(failures, skipped)``.

        Dispatches through submit()/exception() rather than
        ``list(executor.map(...))``. map is materialised eagerly, so the first
        worker exception re-raises out of list() and the surviving workers'
        results are discarded -- even though each of them has already run its
        own cr.commit() and made its writes durable. The run would end partially
        applied with no record of what the siblings managed to do. Mirrors the
        dispatch the metadata repair pass already uses.

        Waits at most _get_sync_chunk_timeout() for the whole batch rather
        than the unconditional wait an ``with ThreadPoolExecutor(...) as
        executor:`` block implies (its implicit shutdown(wait=True) has no
        timeout). A chunk that is still running past the deadline is
        abandoned for this run -- reported as failures so its ids stay
        pending and callers exclude them -- and its cancel event is set so it
        stops before starting its next attachment.
        """
        chunks_by_slot = [(i, pending_ids[i::concurrency]) for i in range(concurrency)]
        chunks_by_slot = [(i, c) for i, c in chunks_by_slot if c]
        cancel = threading.Event()
        dbname, uid = self.env.cr.dbname, self.env.uid
        context = dict(self.env.context, **{SYNC_CANCEL_KEY: cancel})
        executor = ThreadPoolExecutor(max_workers=len(chunks_by_slot))
        try:
            futures = [
                (executor.submit(worker, dbname, uid, context, chunk, slot), slot, chunk)
                for slot, chunk in chunks_by_slot
            ]
            _done, not_done = concurrent.futures.wait(
                [future for future, _slot, _chunk in futures],
                timeout=self._get_sync_chunk_timeout())
            if not_done:
                # Timed-out workers stop before their next attachment.
                cancel.set()
        finally:
            executor.shutdown(wait=False)

        failures = []
        skipped = []
        for future, slot, chunk in futures:
            if future in not_done:
                _logger.error(
                    "S3 filestore: sync slot %s did not finish within %ss; abandoning its "
                    "%d attachment(s) for this run so the cron job can return and release "
                    "the ir_cron row lock. The slot is told to stop after the attachment it "
                    "is on; its ids are excluded for the rest of this run.",
                    slot, self._get_sync_chunk_timeout(), len(chunk))
                failures.extend((attach_id, "sync slot timed out") for attach_id in chunk)
                continue
            exc = future.exception()
            if exc is None:
                chunk_failures, chunk_skipped = future.result()
                failures.extend(chunk_failures)
                skipped.extend(chunk_skipped)
            else:
                _logger.error(
                    "S3 filestore: sync slot %s failed, its %d attachment(s) stay pending",
                    slot, len(chunk), exc_info=exc)
                failures.extend((attach_id, repr(exc)) for attach_id in chunk)
        return failures, skipped

    @api.model
    def _get_sync_concurrency(self):
        """How many chunks to relocate in parallel.

        Defaults to 1. Chunks are striped by id, which makes their input sets
        disjoint but not their write sets: relocating one attachment can cascade
        into deletes on rows belonging to another chunk, and under REPEATABLE
        READ that is a serialization failure. _SYNC_CONTEXT removes the cascade
        this module was actually bitten by (documents thumbnails) and
        _run_sync_chunk() turns a collision into a retry rather than an aborted
        run, but the hazard class is not provably gone: any stored compute
        depending on ir_attachment.checksum can reintroduce it. Raise
        s3_filestore.sync_concurrency (ceiling 8) once it is verified against
        the modules actually installed.
        """
        icp = self.env['ir.config_parameter'].sudo()
        concurrency = int(icp.get_param('s3_filestore.sync_concurrency', '1') or '1')
        return max(1, min(concurrency, 8))

    @api.model
    def _get_read_concurrency(self):
        """How many distinct S3 keys _compute_raw() fetches in parallel.

        Unlike _get_sync_concurrency(), a read that fails only fails its own
        key -- there is no write to cascade into another row, so this can
        default higher than the sync ceiling. Raise s3_filestore.read_concurrency
        (ceiling MAX_READ_CONCURRENCY) if a view still asks for more keys than
        the default comfortably batches.
        """
        icp = self.env['ir.config_parameter'].sudo()
        concurrency = int(
            icp.get_param('s3_filestore.read_concurrency', str(DEFAULT_READ_CONCURRENCY))
            or DEFAULT_READ_CONCURRENCY)
        return max(1, min(concurrency, MAX_READ_CONCURRENCY))

    @api.model
    def _get_sync_batch_size(self):
        """How many attachments _cron_sync_to_s3()/_cron_sync_from_s3() move per pass.

        Mirrors _cron_reconcile_s3()'s own reconcile_batch_size: a system
        parameter an operator can raise or lower without a deploy, defaulting
        to the value the crons already hardcoded.
        """
        icp = self.env['ir.config_parameter'].sudo()
        return max(1, int(icp.get_param('s3_filestore.sync_batch_size', str(SYNC_BATCH_SIZE)) or SYNC_BATCH_SIZE))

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
    def _batch_made_progress(self, pending_ids, failures):
        """Whether anything in this batch actually moved.

        The _sync_batch_* helpers have no _exclude_ids window, so their
        callers loop on this answer alone. Before _sync_ids() rolled a failed
        row back, a failure still moved the row -- that was the bug -- so
        "is anything pending?" terminated. Now it does not: a row that keeps
        failing is selected again by the next call, and reporting work left
        would spin forever. The crons do not use this; they step over failed
        ids for the rest of the run instead.
        """
        return len({attach_id for attach_id, _error in failures}) < len(pending_ids)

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

        failures, _skipped = self._sync_ids_to_s3(self.env, pending_ids)
        self._register_sync_failures(icp, failures, 's3_filestore.sync_failed_count', 's3_filestore.sync_last_error')
        return self._batch_made_progress(pending_ids, failures)

    @api.model
    def _cron_sync_to_s3(self, batch_size=None, time_budget=None, cpu_budget=None):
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

        if batch_size is None:
            batch_size = self._get_sync_batch_size()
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
        skipped_ids = set()      # cannot converge; the source could not be read
        deferred_ids = set()     # raised this run; retried on the next one
        while True:
            pending_ids = self.search(
                self._exclude_ids(self._get_pending_s3_domain(), skipped_ids | deferred_ids),
                limit=batch_size).ids
            if not pending_ids:
                icp.set_param('s3_filestore.sync_state', 'done')
                icp.set_param('s3_filestore.sync_finished_at', fields.Datetime.now())
                self._clear_sync_progress_slots('s3_filestore.sync')
                break

            if previous_pending_ids is not None and set(pending_ids) == previous_pending_ids:
                # A whole batch that did not shrink: nothing in it can converge.
                # Record it and step over it for the rest of this run rather
                # than ending here -- ir.attachment._order is id desc, so
                # aborting would strand every attachment below these behind a
                # handful of unconvergent rows, which is the shape of the
                # original defect minus the infinite loop.
                self._register_stuck_pending_as_failures(
                    icp, pending_ids, 's3_filestore.sync_failed_count', 's3_filestore.sync_last_error')
                skipped_ids.update(pending_ids)
                previous_pending_ids = None
                continue
            previous_pending_ids = set(pending_ids)

            if concurrency <= 1:
                on_progress = lambda attach: self._report_sync_progress('s3_filestore.sync', 0, attach)
                failures, skipped = self._sync_ids_to_s3(
                    self.env, pending_ids, on_progress=on_progress)
            else:
                failures, skipped = self._dispatch_sync_chunks(
                    pending_ids, concurrency, self._sync_chunk_to_s3_worker)
            skipped_ids.update(skipped)
            # A failed row now stays pending, and _order is id desc, so it is
            # the head of the very next search. The stuck-batch guard above
            # cannot help while the batch still shrinks, so at a partial
            # failure rate the run would re-attempt the same rows every pass
            # -- during an outage each attempt is a timeout, spending the
            # budget on rows that cannot move. Step over them for the rest of
            # the run; _exclude_ids is per-run and never persisted, so a
            # transient S3 outage is retried on the next tick.
            deferred_ids.update(attach_id for attach_id, _error in failures)

            self._register_sync_failures(
                icp, failures, 's3_filestore.sync_failed_count', 's3_filestore.sync_last_error')
            self.env.cr.commit()

            if time.time() - start > time_budget or (
                cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget
            ):
                # Everything this run owes is made durable first, so a failed
                # stats refresh can only cost a stale dashboard number -- not
                # the slot clearing, and not the self-trigger that resumes the
                # run instead of waiting for the next 15-minute tick.
                self._clear_sync_progress_slots('s3_filestore.sync')
                self.env.ref('s3_filestore.ir_cron_sync_to_s3')._trigger()
                self.env.cr.commit()
                self._refresh_s3_stats_safe()
                return
        # Same ordering on the way out: the break above queued done/finished_at
        # and the slot clearing but did not commit them.
        self.env.cr.commit()
        self._refresh_s3_stats_safe()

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

        failures, _skipped = self._sync_ids_from_s3(self.env, pending_ids)
        self._register_sync_failures(
            icp, failures, 's3_filestore.sync_back_failed_count', 's3_filestore.sync_back_last_error')
        return self._batch_made_progress(pending_ids, failures)

    @api.model
    def _cron_sync_from_s3(self, batch_size=None, time_budget=None, cpu_budget=None):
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

        if batch_size is None:
            batch_size = self._get_sync_batch_size()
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
        skipped_ids = set()      # cannot converge; the source could not be read
        deferred_ids = set()     # raised this run; retried on the next one
        while True:
            pending_ids = self.search(
                self._exclude_ids(self._get_pending_local_domain(), skipped_ids | deferred_ids),
                limit=batch_size).ids
            if not pending_ids:
                icp.set_param('s3_filestore.sync_back_state', 'done')
                icp.set_param('s3_filestore.sync_back_finished_at', fields.Datetime.now())
                self._clear_sync_progress_slots('s3_filestore.sync_back')
                break

            if previous_pending_ids is not None and set(pending_ids) == previous_pending_ids:
                # See _cron_sync_to_s3(): step over a batch that cannot
                # converge rather than stranding everything behind it.
                self._register_stuck_pending_as_failures(
                    icp, pending_ids, 's3_filestore.sync_back_failed_count', 's3_filestore.sync_back_last_error')
                skipped_ids.update(pending_ids)
                previous_pending_ids = None
                continue
            previous_pending_ids = set(pending_ids)

            if concurrency <= 1:
                on_progress = lambda attach: self._report_sync_progress('s3_filestore.sync_back', 0, attach)
                failures, skipped = self._sync_ids_from_s3(
                    self.env, pending_ids, on_progress=on_progress)
            else:
                failures, skipped = self._dispatch_sync_chunks(
                    pending_ids, concurrency, self._sync_chunk_from_s3_worker)
            skipped_ids.update(skipped)
            # See _cron_sync_to_s3(): step over rows that raised for the rest
            # of this run so a partial outage cannot spend the budget
            # retrying them.
            deferred_ids.update(attach_id for attach_id, _error in failures)

            self._register_sync_failures(
                icp, failures, 's3_filestore.sync_back_failed_count', 's3_filestore.sync_back_last_error')
            self.env.cr.commit()

            if time.time() - start > time_budget or (
                cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget
            ):
                # See _cron_sync_to_s3(): commit what the run owes, then let
                # the stats refresh fail harmlessly if it is going to.
                self._clear_sync_progress_slots('s3_filestore.sync_back')
                self.env.ref('s3_filestore.ir_cron_sync_from_s3')._trigger()
                self.env.cr.commit()
                self._refresh_s3_stats_safe()
                return
        self.env.cr.commit()
        self._refresh_s3_stats_safe()

    @api.model
    def _get_repair_batch(self, last_id, batch_size):
        """Up to batch_size distinct S3 keys, past the ``last_id`` cursor.

        Grouped by store_fname so a key shared by many attachments is checked
        once, and ordered by the group's lowest id so the cursor moves forward
        across cron slices.

        The cursor is compared in HAVING, against the group's min(id), not in
        WHERE against each row: filtering rows first would leave the remaining
        rows of an already-processed key forming a fresh group with a higher
        min(id), and the key would be re-checked once per attachment sharing it.
        """
        self.env.cr.execute("""
              SELECT min(id) AS from_id, store_fname
                FROM ir_attachment
               WHERE type = 'binary' AND store_fname LIKE %s
            GROUP BY store_fname
              HAVING min(id) > %s
            ORDER BY from_id
               LIMIT %s
        """, [S3_MARKER + '%', last_id, batch_size])
        return self.env.cr.fetchall()

    @api.model
    def _get_synced_repair_batch(self, last_id, batch_size):
        """Up to batch_size dangling-pointer rows, past the ``last_id`` cursor.

        A row here still has a local-looking store_fname -- _sync_ids() never
        relocated it, most often because _unreadable_payload_error() found its
        local copy unreadable and deliberately left it alone. s3_synced already
        reads false for it, same as a genuinely pending upload; _repair_synced_flags()
        is what tells the two apart.

        s3_synced is a stored compute: a row written earlier in this same,
        still-open transaction can have its new value sitting in the ORM's
        pending-recompute queue with nothing yet written to the column this
        raw query reads. flush_model() first, or such a row reads back NULL
        here -- which `s3_synced = false` does not match -- and is silently
        skipped by this repair pass for the rest of the transaction.
        """
        self.flush_model(['s3_synced'])
        self.env.cr.execute("""
              SELECT id, store_fname, checksum
                FROM ir_attachment
               WHERE type = 'binary' AND s3_synced = false
                 AND store_fname IS NOT NULL AND store_fname <> ''
                 AND store_fname NOT LIKE %s
                 AND checksum IS NOT NULL AND checksum <> ''
                 AND id > %s
            ORDER BY id
               LIMIT %s
        """, [S3_MARKER + '%', last_id, batch_size])
        return self.env.cr.fetchall()

    @api.model
    def _get_desired_s3_metadata(self, key, declared_mimetype=None, current_content_type=None):
        content_type = declared_mimetype or self._get_s3_declared_mimetype(key)
        if not content_type and current_content_type and current_content_type not in _UNINFORMATIVE_MIMETYPES:
            # Already informative, and strictly cheaper than a sniff.
            content_type = current_content_type
        if not content_type:
            # No row carries a usable mimetype and the stored Content-Type (if
            # any) is uninformative, so the bytes are the only source left.
            # Bounded to a header-sized read, not the whole object.
            content_type = guess_mimetype(
                self._file_read(S3_MARKER + key, size=S3_SNIFF_BYTES)) or GENERIC_MIMETYPE
        # The key's last segment is the sha1 the object is addressed by.
        return self._get_s3_object_metadata(content_type, key.rsplit('/', 1)[-1])

    @api.model
    def _repair_s3_object_metadata(self, key, declared_mimetype=None):
        """Rewrite the object's metadata if it drifted.

        Returns ``'fixed'``, ``'unchanged'`` or ``'skipped'`` (object too
        large to copy in a single part).

        Uses copy_object with MetadataDirective=REPLACE, a server-side rewrite
        of the metadata only: the bytes are never downloaded or re-uploaded.
        """
        bucket = self._get_s3_bucket()
        client = bucket.meta.client
        head = client.head_object(Bucket=bucket.name, Key=key)
        if head.get('ContentLength', 0) > S3_MAX_SINGLE_PART_COPY:
            _logger.info(
                "S3 metadata repair: key %s is too large (%s bytes) for a single-part "
                "copy, skipping", key, head.get('ContentLength'))
            return 'skipped'

        desired = self._get_desired_s3_metadata(key, declared_mimetype, head.get('ContentType'))
        # MetadataDirective=REPLACE replaces every system header, not just the
        # ones this module models. Anything else set on the object has to be
        # carried through the copy, and folded into the comparison too, or the
        # check can never see the drift the copy would otherwise cause.
        carried = {
            header: head[header] for header in (
                'ContentDisposition', 'ContentEncoding', 'ContentLanguage',
                'Expires', 'WebsiteRedirectLocation')
            if head.get(header)
        }
        desired = {**desired, **carried}

        current = {'ContentType': head.get('ContentType'), 'Metadata': head.get('Metadata') or {}}
        if head.get('CacheControl'):
            current['CacheControl'] = head['CacheControl']
        current.update(carried)
        if current == desired:
            return 'unchanged'

        client.copy_object(
            Bucket=bucket.name,
            Key=key,
            CopySource={'Bucket': bucket.name, 'Key': key},
            MetadataDirective='REPLACE',
            **desired,
        )
        return 'fixed'

    @api.model
    def _repair_keys(self, env, batch, mimetypes_by_key, slot=None):
        """Repair one batch of ``(from_id, store_fname)`` rows using env's cursor.

        Returns ``(fixed, skipped, missing, failures)``.

        ``missing`` is counted apart from ``skipped``: a row whose object is
        gone is a dangling pointer -- the data-loss condition the
        reconciliation cron exists to find -- while ``skipped`` is the benign
        "too large for a single-part copy". Folding the two together is why
        this pass already detected the customer's loss and never reported it.
        """
        fixed = 0
        skipped = 0
        missing = 0
        failures = []
        for from_id, store_fname in batch:
            key = store_fname[len(S3_MARKER):]
            if slot is not None:
                env['ir.attachment']._report_repair_progress(slot, from_id, key)
            try:
                result = env['ir.attachment']._repair_s3_object_metadata(
                    key, mimetypes_by_key.get(key))
            except ClientError as e:
                if _s3_error_code(e) in _S3_MISSING_ERROR_CODES:
                    _logger.warning(
                        "S3 metadata repair: object gone for key %s (attachment %s)",
                        key, from_id)
                    missing += 1
                    continue
                _logger.exception("Failed to repair metadata for s3 key %s", key)
                failures.append((from_id, repr(sys.exc_info()[1])))
                continue
            except Exception:
                _logger.exception("Failed to repair metadata for s3 key %s", key)
                failures.append((from_id, repr(sys.exc_info()[1])))
                continue
            if result == 'fixed':
                fixed += 1
            elif result == 'skipped':
                skipped += 1
        return fixed, skipped, missing, failures

    @api.model
    def _repair_synced_flags(self, env, batch):
        """Flip s3_synced for rows in ``batch`` whose bytes are already on S3.

        A row only qualifies once its local copy is confirmed gone: one whose
        local file still exists is genuinely pending its own upload and must be
        left for _cron_sync_to_s3(), not marked synced just because some other
        attachment already pushed the same content under the same
        content-addressed key.
        """
        bucket = env['ir.attachment']._get_s3_bucket()
        client = bucket.meta.client
        fixed_ids = []
        for attach_id, store_fname, checksum in batch:
            if os.path.isfile(env['ir.attachment']._full_path(store_fname)):
                continue
            key = env['ir.attachment']._get_s3_key(checksum)
            try:
                client.head_object(Bucket=bucket.name, Key=key)
            except ClientError as e:
                if _s3_error_code(e) not in _S3_MISSING_ERROR_CODES:
                    _logger.exception(
                        "S3 synced-flag repair: could not verify key %s (attachment %s)",
                        key, attach_id)
                continue
            fixed_ids.append(attach_id)
        if fixed_ids:
            env['ir.attachment'].browse(fixed_ids).write({'s3_synced': True})

    @api.model
    def _repair_chunk_worker(self, dbname, uid, context, batch, mimetypes_by_key, slot):
        # Its own cursor, like the sync workers: progress reporting writes to
        # ir.config_parameter, and a psycopg2 cursor is not shareable between
        # threads.
        with db_connect(dbname).cursor() as cr:
            env = api.Environment(cr, uid, context)
            result = env['ir.attachment']._repair_keys(env, batch, mimetypes_by_key, slot=slot)
            cr.commit()
        return result

    @api.model
    def _report_repair_progress(self, slot, from_id, key):
        icp = self.env['ir.config_parameter'].sudo()
        icp.set_param(f's3_filestore.repair.slot_{slot}.file_id', str(from_id))
        icp.set_param(f's3_filestore.repair.slot_{slot}.file_name', key)
        icp.set_param(f's3_filestore.repair.slot_{slot}.store_fname', S3_MARKER + key)
        icp.set_param(f's3_filestore.repair.slot_{slot}.file_size', '0')

    @api.model
    def _cron_repair_s3_metadata(self, batch_size=100, time_budget=None, cpu_budget=None):
        icp = self.env['ir.config_parameter'].sudo()
        try:
            self._check_s3_access_allowed(_("repairing"))
        except UserError as e:
            icp.set_param('s3_filestore.repair_state', 'blocked')
            icp.set_param('s3_filestore.repair_last_error', str(e))
            self._clear_sync_progress_slots('s3_filestore.repair')
            return
        if self._storage() != 's3':
            icp.set_param('s3_filestore.repair_state', 'idle')
            self._clear_sync_progress_slots('s3_filestore.repair')
            return

        was_running = icp.get_param('s3_filestore.repair_state') == 'running'
        icp.set_param('s3_filestore.repair_state', 'running')
        if not was_running:
            icp.set_param('s3_filestore.repair_started_at', fields.Datetime.now())
        start = time.time()
        if time_budget is None:
            time_budget = self._get_cron_time_budget()
        if cpu_budget is None:
            cpu_budget = self._get_cron_cpu_budget()
        cpu_start = self._get_process_cpu_time()
        concurrency = self._get_sync_concurrency()
        last_id = int(icp.get_param('s3_filestore.repair_last_id', '0') or '0')

        try:
            while True:
                batch = self._get_repair_batch(last_id, batch_size)
                if not batch:
                    icp.set_param('s3_filestore.repair_state', 'done')
                    icp.set_param('s3_filestore.repair_finished_at', fields.Datetime.now())
                    # Next run starts over: a repeat pass is the point of the action.
                    icp.set_param('s3_filestore.repair_last_id', '0')
                    self._clear_sync_progress_slots('s3_filestore.repair')
                    break

                keys = [fname[len(S3_MARKER):] for _from_id, fname in batch]
                mimetypes_by_key = self._get_s3_declared_mimetypes(keys)

                if concurrency <= 1:
                    results = [self._repair_keys(self.env, batch, mimetypes_by_key, slot=0)]
                else:
                    chunks_by_slot = [(i, batch[i::concurrency]) for i in range(concurrency)]
                    chunks_by_slot = [(i, c) for i, c in chunks_by_slot if c]
                    dbname, uid, context = self.env.cr.dbname, self.env.uid, self.env.context
                    executor = ThreadPoolExecutor(max_workers=len(chunks_by_slot))
                    try:
                        futures = [
                            (executor.submit(
                                self._repair_chunk_worker,
                                dbname, uid, context, chunk, mimetypes_by_key, slot), slot, chunk)
                            for slot, chunk in chunks_by_slot
                        ]
                        # Bounded wait: a hung boto3 call must not hold the cron row.
                        _done, not_done = concurrent.futures.wait(
                            [future for future, _slot, _chunk in futures],
                            timeout=self._get_sync_chunk_timeout())
                    finally:
                        executor.shutdown(wait=False)
                    results = []
                    for future, slot, chunk in futures:
                        if future in not_done:
                            _logger.error(
                                "S3 metadata repair worker %s did not finish within %ss; "
                                "abandoning its %d key(s) for this pass",
                                slot, self._get_sync_chunk_timeout(), len(chunk))
                            results.append(
                                (0, 0, 0, [(from_id, "repair slot timed out") for from_id, _fname in chunk]))
                            continue
                        exc = future.exception()
                        if exc is None:
                            results.append(future.result())
                        else:
                            _logger.error(
                                "S3 metadata repair worker %s failed", slot, exc_info=exc)
                            results.append(
                                (0, 0, 0, [(from_id, repr(exc)) for from_id, _fname in chunk]))

                fixed = sum(chunk_fixed for chunk_fixed, _s, _m, _f in results)
                skipped = sum(chunk_skipped for _c, chunk_skipped, _m, _f in results)
                missing = sum(chunk_missing for _c, _s, chunk_missing, _f in results)
                failures = [f for _c, _s, _m, chunk_failures in results for f in chunk_failures]
                self._register_sync_failures(
                    icp, failures, 's3_filestore.repair_failed_count', 's3_filestore.repair_last_error')
                icp.set_param(
                    's3_filestore.repair_checked_count',
                    str(int(icp.get_param('s3_filestore.repair_checked_count', '0') or '0') + len(batch)))
                icp.set_param(
                    's3_filestore.repair_fixed_count',
                    str(int(icp.get_param('s3_filestore.repair_fixed_count', '0') or '0') + fixed))
                icp.set_param(
                    's3_filestore.repair_skipped_count',
                    str(int(icp.get_param('s3_filestore.repair_skipped_count', '0') or '0') + skipped))
                icp.set_param(
                    's3_filestore.repair_missing_count',
                    str(int(icp.get_param('s3_filestore.repair_missing_count', '0') or '0') + missing))
                last_id = max(from_id for from_id, _fname in batch)
                icp.set_param('s3_filestore.repair_last_id', str(last_id))
                self.env.cr.commit()

                if time.time() - start > time_budget or (
                    cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget
                ):
                    self._clear_sync_progress_slots('s3_filestore.repair')
                    self.env.ref('s3_filestore.ir_cron_repair_s3_metadata')._trigger()
                    self.env.cr.commit()
                    return

            # -- s3_synced repair for legacy dangling pointers -------------
            synced_last_id = int(icp.get_param('s3_filestore.repair_synced_last_id', '0') or '0')
            while True:
                batch = self._get_synced_repair_batch(synced_last_id, batch_size)
                if not batch:
                    icp.set_param('s3_filestore.repair_synced_last_id', '0')
                    break
                self._repair_synced_flags(self.env, batch)
                synced_last_id = max(row[0] for row in batch)
                icp.set_param('s3_filestore.repair_synced_last_id', str(synced_last_id))
                if time.time() - start > time_budget or (
                    cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget
                ):
                    self.env.ref('s3_filestore.ir_cron_repair_s3_metadata')._trigger()
                    self.env.cr.commit()
                    return
                self.env.cr.commit()
        except Exception as e:
            icp.set_param('s3_filestore.repair_state', 'failed')
            icp.set_param('s3_filestore.repair_last_error', repr(e))
            self._clear_sync_progress_slots('s3_filestore.repair')
            self.env.cr.commit()
            raise

    @api.model
    def trigger_s3_metadata_repair(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("You are not allowed to access the S3 filestore dashboard."))
        self._check_s3_access_allowed(_("repairing"))
        if self._storage() != 's3':
            raise UserError(_(
                "Metadata repair only applies while attachments are stored on S3. "
                "Change the 'ir_attachment.location' system parameter first."))
        icp = self.env['ir.config_parameter'].sudo()
        if icp.get_param('s3_filestore.repair_state') == 'running' and not self._is_sync_stale(
                's3_filestore.repair_started_at'):
            return {'already_running': True}
        icp.set_param('s3_filestore.repair_state', 'running')
        icp.set_param('s3_filestore.repair_started_at', fields.Datetime.now())
        icp.set_param('s3_filestore.repair_failed_count', '0')
        icp.set_param('s3_filestore.repair_last_error', '')
        icp.set_param('s3_filestore.repair_checked_count', '0')
        icp.set_param('s3_filestore.repair_fixed_count', '0')
        icp.set_param('s3_filestore.repair_skipped_count', '0')
        icp.set_param('s3_filestore.repair_missing_count', '0')
        icp.set_param('s3_filestore.repair_last_id', '0')
        icp.set_param('s3_filestore.repair_synced_last_id', '0')
        self.env.ref('s3_filestore.ir_cron_repair_s3_metadata')._trigger()
        return {'already_running': False}

    # -- consistency reconciliation ---------------------------------------

    @api.model
    def _diff_key_windows(self, db_keys, s3_keys, prefix, db_exhausted, s3_exhausted):
        """One window of the sorted merge between DB pointers and bucket keys.

        ``db_keys`` and ``s3_keys`` are ascending, byte-ordered, and both are
        full S3 keys with the ``s3://`` marker already stripped, so they
        compare directly -- the prefix is part of both sides.

        Returns ``(missing, orphans, out_of_prefix, boundary)``. Verdicts are
        only emitted up to ``boundary``: past the last key of a page that is
        still being fed, the other side has not been seen yet, and a key
        beyond it would be reported purely for being late in the alphabet.
        Everything past ``boundary`` is re-read in the next window.
        ``boundary`` is None once both sides are exhausted, which is what ends
        the pass.

        Pure: no I/O, no cursor, no bucket. The merge is the part that has to
        be right, so it is the part that is testable without mocks.
        """
        limits = []
        if not db_exhausted:
            limits.append(db_keys[-1] if db_keys else '')
        if not s3_exhausted:
            limits.append(s3_keys[-1] if s3_keys else '')
        boundary = min(limits) if limits else None

        def judgeable(key):
            return boundary is None or key <= boundary

        # A key_prefix that was changed after objects were written leaves rows
        # pointing outside the current prefix. The listing is filtered by that
        # prefix, so those keys can never match and would all be reported
        # missing. They are a configuration fact, not a loss: count them apart
        # and keep them out of the merge.
        out_of_prefix = [key for key in db_keys if not key.startswith(prefix)]
        db_in_prefix = [key for key in db_keys if key.startswith(prefix)]

        missing = []
        orphans = []
        i = j = 0
        while i < len(db_in_prefix) and j < len(s3_keys):
            db_key, s3_key = db_in_prefix[i], s3_keys[j]
            if db_key == s3_key:
                i += 1
                j += 1
            elif db_key < s3_key:
                if judgeable(db_key):
                    missing.append(db_key)
                i += 1
            else:
                if judgeable(s3_key):
                    orphans.append(s3_key)
                j += 1
        missing.extend(key for key in db_in_prefix[i:] if judgeable(key))
        orphans.extend(key for key in s3_keys[j:] if judgeable(key))
        return missing, orphans, [k for k in out_of_prefix if judgeable(k)], boundary

    @api.model
    def _get_reconcile_db_keys(self, after_key, limit):
        """Up to ``limit`` distinct S3 keys referenced by ir_attachment, byte-ordered.

        COLLATE "C" is not optional. The merge against ListObjects is only
        correct in byte order, and the database's default collation is not
        byte order. glibc happens to agree for the current ``xx/<sha1>``
        keyspace, which is exactly why dropping it would pass every test here
        and then mis-pair every key the day someone sets a key_prefix with
        punctuation in it.

        No ``type = 'binary'`` filter, unlike _get_repair_batch(): any row
        holding an s3:// pointer is a row that can lose its bytes.
        """
        self.env.cr.execute(SQL(
            """
            SELECT DISTINCT store_fname COLLATE "C" AS fname
            FROM ir_attachment
            WHERE store_fname LIKE %(marker)s
              AND store_fname COLLATE "C" > %(after)s
            ORDER BY fname
            LIMIT %(limit)s
            """,
            marker=S3_MARKER + '%',
            after=S3_MARKER + after_key,
            limit=limit,
        ))
        return [row[0][len(S3_MARKER):] for row in self.env.cr.fetchall()]

    @api.model
    def _get_reconcile_s3_keys(self, after_key, limit):
        """Up to ``limit`` bucket keys under the configured prefix, after ``after_key``.

        bucket.objects is a ListObjects (v1) collection, so the resume kwarg
        is Marker (exclusive), not StartAfter.
        """
        bucket = self._get_s3_bucket()
        collection = bucket.objects.filter(Prefix=self._get_s3_key_prefix())
        if after_key:
            collection = collection.filter(Marker=after_key)
        return [obj.key for obj in collection.limit(limit)]

    @api.model
    def _confirm_reconcile_missing(self, candidate_keys):
        """``([(id, key, name, res_model, res_id)], errors)`` for keys really gone.

        Two steps, because a set-diff of two snapshots taken minutes apart is
        a list of suspects, not a verdict. The DB re-select drops keys whose
        attachment was unlinked while the run was in flight -- its object is
        legitimately gone too -- and supplies the ids the sample needs. The
        head_object then drops keys whose object was written after the listing
        had already passed them. Both sets are empty on a healthy database, so
        confirmation costs nothing when nothing is wrong.
        """
        if not candidate_keys:
            return [], []
        rows = []
        for chunk in split_every(self.env.cr.IN_MAX, candidate_keys):
            self.env.cr.execute("""
                SELECT min(id), store_fname, min(name), min(res_model), min(res_id)
                FROM ir_attachment
                WHERE store_fname IN %s
                GROUP BY store_fname
            """, [tuple(S3_MARKER + key for key in chunk)])
            rows.extend(self.env.cr.fetchall())

        bucket = self._get_s3_bucket()
        client = bucket.meta.client
        confirmed = []
        errors = []
        for attach_id, store_fname, name, res_model, res_id in rows:
            key = store_fname[len(S3_MARKER):]
            try:
                client.head_object(Bucket=bucket.name, Key=key)
            except ClientError as e:
                if _s3_error_code(e) in _S3_MISSING_ERROR_CODES:
                    confirmed.append((attach_id, key, name, res_model, res_id))
                    continue
                # Anything that is not a definite "not there" is an error, not
                # a verdict. Reporting a transient 500 as data loss is how a
                # checker stops being believed.
                _logger.exception("S3 reconcile: could not verify key %s", key)
                errors.append((attach_id, repr(e)))
        return confirmed, errors

    @api.model
    def _confirm_reconcile_orphans(self, candidate_keys):
        """Keys that still have no ir_attachment row referencing them.

        Never deletes, and nothing in this module deletes on the strength of
        this answer. Keys are the sha1 of their own content, so two databases
        sharing a bucket share keys and a delete driven by one database's row
        set would destroy the other's data; and an object written by a
        transaction that has not committed yet is indistinguishable from an
        orphan. Reporting is the whole feature.
        """
        if not candidate_keys:
            return []
        still_orphaned = set(candidate_keys)
        for chunk in split_every(self.env.cr.IN_MAX, candidate_keys):
            chunk = tuple(chunk)
            self.env.cr.execute(
                "SELECT DISTINCT store_fname FROM ir_attachment WHERE store_fname IN %s",
                [tuple(S3_MARKER + key for key in chunk)])
            for (store_fname,) in self.env.cr.fetchall():
                still_orphaned.discard(store_fname[len(S3_MARKER):])
        return [key for key in candidate_keys if key in still_orphaned]

    @api.model
    def _append_reconcile_sample(self, icp, param, lines):
        """Keep the first RECONCILE_SAMPLE_SIZE offenders in ``param``."""
        if not lines:
            return
        current = icp.get_param(param, '') or ''
        kept = [line for line in current.split('\n') if line]
        if len(kept) >= RECONCILE_SAMPLE_SIZE:
            return
        kept.extend(lines[:RECONCILE_SAMPLE_SIZE - len(kept)])
        icp.set_param(param, '\n'.join(kept))

    @api.model
    def _bump_reconcile_count(self, icp, param, delta):
        if not delta:
            return
        icp.set_param(param, str(int(icp.get_param(param, '0') or '0') + delta))

    @api.model
    def _cron_reconcile_s3(self, batch_size=None, time_budget=None, cpu_budget=None):
        """Compare what the database claims against what the bucket holds.

        Reports, and only reports: missing objects (a row points at an object
        that is not there) and orphans (an object no row references). It never
        deletes an orphan and never tries to repair a missing object -- there
        is nothing to re-upload from, since db_datas was cleared when the
        pointer was written, so the only recovery is a restore from backup.

        Unlike _cron_repair_s3_metadata() this does *not* stop when
        ir_attachment.location is no longer 's3'. During and after a sync-back
        the s3:// pointers still exist and are still what can vanish, which is
        exactly when an admin wants to know. It gates on a bucket being
        configured instead.
        """
        icp = self.env['ir.config_parameter'].sudo()
        try:
            # Read-only, so this is not required by _check_s3_access_allowed's
            # own contract. But a neutralized copy's rows point at the
            # *production* bucket it must not touch, so any number it produced
            # would be a claim about a database it is not. A false alarm in
            # the one feature whose job is to be believed is worse than no
            # signal, so say so on the dashboard instead of going quiet.
            self._check_s3_access_allowed(_("reconciling"))
        except UserError as e:
            icp.set_param('s3_filestore.reconcile_state', 'blocked')
            icp.set_param('s3_filestore.reconcile_last_error', str(e))
            return
        try:
            # Nothing to reconcile against, which is a configuration state
            # rather than a problem -- and deliberately *not* a check on
            # ir_attachment.location. See the docstring.
            self._get_s3_bucket()
        except UserError as e:
            icp.set_param('s3_filestore.reconcile_state', 'idle')
            icp.set_param('s3_filestore.reconcile_last_error', str(e))
            return

        was_running = icp.get_param('s3_filestore.reconcile_state') == 'running'
        icp.set_param('s3_filestore.reconcile_state', 'running')
        if not was_running:
            icp.set_param('s3_filestore.reconcile_started_at', fields.Datetime.now())
            icp.set_param('s3_filestore.reconcile_checked_count', '0')
            icp.set_param('s3_filestore.reconcile_missing_count', '0')
            icp.set_param('s3_filestore.reconcile_orphan_count', '0')
            icp.set_param('s3_filestore.reconcile_out_of_prefix_count', '0')
            icp.set_param('s3_filestore.reconcile_failed_count', '0')
            icp.set_param('s3_filestore.reconcile_missing_sample', '')
            icp.set_param('s3_filestore.reconcile_orphan_sample', '')
        start = time.time()
        if batch_size is None:
            batch_size = int(icp.get_param(
                's3_filestore.reconcile_batch_size', str(RECONCILE_BATCH_SIZE))
                or RECONCILE_BATCH_SIZE)
        # A window of zero would report both sides as never exhausted while
        # reading nothing, so the cursor would never advance.
        batch_size = max(1, batch_size)
        if time_budget is None:
            time_budget = self._get_cron_time_budget()
        if cpu_budget is None:
            cpu_budget = self._get_cron_cpu_budget()
        cpu_start = self._get_process_cpu_time()

        prefix = self._get_s3_key_prefix()
        if not prefix:
            _logger.warning(
                "S3 reconcile: no s3_filestore.key_prefix is set, so every object in the "
                "bucket is compared against this database's rows. If the bucket is shared "
                "with another database, its objects will be reported as orphans.")
        last_key = icp.get_param('s3_filestore.reconcile_last_key', '') or ''
        verified = 0

        try:
            while True:
                db_keys = self._get_reconcile_db_keys(last_key, batch_size)
                s3_keys = self._get_reconcile_s3_keys(last_key, batch_size)
                missing_candidates, orphan_candidates, out_of_prefix, boundary = (
                    self._diff_key_windows(
                        db_keys, s3_keys, prefix,
                        len(db_keys) < batch_size, len(s3_keys) < batch_size))

                headroom = max(0, RECONCILE_VERIFY_LIMIT - verified)
                to_verify = missing_candidates[:headroom]
                deferred = len(missing_candidates) - len(to_verify)
                verified += len(to_verify)

                confirmed_missing, errors = self._confirm_reconcile_missing(to_verify)
                confirmed_orphans = self._confirm_reconcile_orphans(orphan_candidates)

                self._bump_reconcile_count(
                    icp, 's3_filestore.reconcile_checked_count', len(db_keys))
                self._bump_reconcile_count(
                    icp, 's3_filestore.reconcile_missing_count', len(confirmed_missing))
                self._bump_reconcile_count(
                    icp, 's3_filestore.reconcile_orphan_count', len(confirmed_orphans))
                self._bump_reconcile_count(
                    icp, 's3_filestore.reconcile_out_of_prefix_count', len(out_of_prefix))
                self._bump_reconcile_count(
                    icp, 's3_filestore.reconcile_failed_count', len(errors))

                if confirmed_missing:
                    # The customer's detection window was log retention, so an
                    # ERROR line is what a log aggregator can actually alert on.
                    _logger.error(
                        "S3 reconcile: %d attachment(s) point at objects that are not in "
                        "the bucket (ids: %s)", len(confirmed_missing),
                        [row[0] for row in confirmed_missing[:RECONCILE_SAMPLE_SIZE]])
                    self._append_reconcile_sample(
                        icp, 's3_filestore.reconcile_missing_sample',
                        ['%s %s,%s %s %s' % (attach_id, res_model or '-', res_id or '-',
                                             name or '-', key)
                         for attach_id, key, name, res_model, res_id in confirmed_missing])
                if confirmed_orphans:
                    self._append_reconcile_sample(
                        icp, 's3_filestore.reconcile_orphan_sample', confirmed_orphans)
                if errors:
                    icp.set_param(
                        's3_filestore.reconcile_last_error',
                        '%s: %s' % (errors[-1][0], errors[-1][1]))
                elif deferred:
                    icp.set_param(
                        's3_filestore.reconcile_last_error',
                        "%d candidate(s) left unverified this slice (verify limit %d "
                        "reached); they are re-checked on the next run"
                        % (deferred, RECONCILE_VERIFY_LIMIT))

                if boundary is None:
                    icp.set_param('s3_filestore.reconcile_state', 'done')
                    icp.set_param('s3_filestore.reconcile_finished_at', fields.Datetime.now())
                    # Next run starts the pass over; a repeat pass is the point.
                    icp.set_param('s3_filestore.reconcile_last_key', '')
                    self.env.cr.commit()
                    break

                last_key = boundary
                icp.set_param('s3_filestore.reconcile_last_key', last_key)
                self.env.cr.commit()

                if time.time() - start > time_budget or (
                    cpu_budget is not None and self._get_process_cpu_time() - cpu_start > cpu_budget
                ):
                    self.env.ref('s3_filestore.ir_cron_reconcile_s3')._trigger()
                    self.env.cr.commit()
                    return
        except Exception as e:
            icp.set_param('s3_filestore.reconcile_state', 'failed')
            icp.set_param('s3_filestore.reconcile_last_error', repr(e))
            self.env.cr.commit()
            raise

    @api.model
    def trigger_s3_reconcile(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("You are not allowed to access the S3 filestore dashboard."))
        self._check_s3_access_allowed(_("reconciling"))
        icp = self.env['ir.config_parameter'].sudo()
        if icp.get_param('s3_filestore.reconcile_state') == 'running' and not self._is_sync_stale(
                's3_filestore.reconcile_started_at'):
            return {'already_running': True}
        icp.set_param('s3_filestore.reconcile_state', 'running')
        icp.set_param('s3_filestore.reconcile_started_at', fields.Datetime.now())
        icp.set_param('s3_filestore.reconcile_last_error', '')
        icp.set_param('s3_filestore.reconcile_checked_count', '0')
        icp.set_param('s3_filestore.reconcile_missing_count', '0')
        icp.set_param('s3_filestore.reconcile_orphan_count', '0')
        icp.set_param('s3_filestore.reconcile_out_of_prefix_count', '0')
        icp.set_param('s3_filestore.reconcile_failed_count', '0')
        icp.set_param('s3_filestore.reconcile_missing_sample', '')
        icp.set_param('s3_filestore.reconcile_orphan_sample', '')
        icp.set_param('s3_filestore.reconcile_last_key', '')
        self.env.ref('s3_filestore.ir_cron_reconcile_s3')._trigger()
        return {'already_running': False}

    @api.model
    def _refresh_s3_stats(self):
        """Recompute the dashboard counts in a single sequential pass over
        ir_attachment and cache them in ir.config_parameter.

        Does not commit, so tests can call it directly on the test cursor
        (mirrors _sync_batch_to_s3). The dashboard (get_s3_sync_status) only
        ever reads the cache, so this is the only place that scans the table.

        Every binary row falls in exactly one of synced/pending/empty, because
        the CASE is ordered and exhaustive rather than three independent
        FILTERs that merely happen to be nearly disjoint. That matters twice
        over. It makes ``synced + pending + empty = total`` a property of the
        query instead of a coincidence -- previously a half-migrated row
        (an s3:// pointer *and* a payload still in db_datas) was counted in
        both synced and pending. And the order has to put pending first,
        matching _pending_s3_sql(), or such a row would read as synced on the
        dashboard while _cron_sync_to_s3() kept selecting it forever: a 100%
        progress bar over a cron that never finishes.

        ``empty`` is the rows with no payload at all -- stale res_field image
        variants, mostly. They can never be pending and can never become
        synced, so folding them into total is what pinned a customer's
        progress bar at 97.5% indefinitely, a gap indistinguishable at a
        glance from real data loss. They are counted and published rather than
        excluded, so that ``SELECT count(*) ... WHERE type = 'binary'`` still
        matches the Total tile.

        ``on_s3_count`` is deliberately separate from ``synced_count``: it
        means "rows whose pointer is on S3", which is what sync-back would
        have to pull down, and it is what feeds the "On S3" tile. The two
        differ only for half-migrated rows.
        """
        icp = self.env['ir.config_parameter'].sudo()
        self.env.cr.execute(SQL(
            """
            SELECT
                count(*) AS total_count,
                count(*) FILTER (WHERE bucket = 'synced') AS synced_count,
                count(*) FILTER (WHERE bucket = 'pending') AS pending_count,
                count(*) FILTER (WHERE bucket = 'empty') AS empty_count,
                count(*) FILTER (WHERE store_fname LIKE %(marker)s) AS on_s3_count
            FROM (
                SELECT store_fname,
                       CASE
                           WHEN %(pending)s THEN 'pending'
                           WHEN store_fname LIKE %(marker)s THEN 'synced'
                           ELSE 'empty'
                       END AS bucket
                FROM ir_attachment
                WHERE type = 'binary'
            ) AS classified
            """,
            pending=self._pending_s3_sql('ir_attachment'),
            marker=S3_MARKER + '%',
        ))
        total_count, synced_count, pending_count, empty_count, on_s3_count = self.env.cr.fetchone()
        # Read the storage *before* any set_param. Every set_param clears the
        # 'stable' ormcache that backs get_param, so a _storage() call placed
        # between two of them is a guaranteed miss: it flushes
        # ir_config_parameter and re-reads it, once for database.is_neutralized
        # and again for ir_attachment.location, twice over. Hoisting removes
        # four needless round trips and keeps this method's writes to one
        # uninterrupted run.
        storage = self._storage()
        icp.set_param('s3_filestore.stats_total_count', str(total_count))
        icp.set_param('s3_filestore.stats_synced_count', str(synced_count))
        icp.set_param('s3_filestore.stats_empty_count', str(empty_count))
        icp.set_param('s3_filestore.stats_pending_count', str(pending_count if storage == 's3' else 0))
        icp.set_param(
            's3_filestore.stats_pending_local_count',
            str(on_s3_count if storage != 's3' else 0))
        icp.set_param('s3_filestore.stats_computed_at', fields.Datetime.now())

    @api.model
    def _refresh_s3_stats_safe(self):
        """_refresh_s3_stats() that can never abort its caller.

        The stats are a cache the dashboard reads; losing one refresh costs a
        stale number until the next tick. The sync run around it is real work
        whose per-batch bookkeeping is already committed, so a dashboard
        counter must never be the thing that rolls it back -- that is how a
        run that lost 789 attachments still reported sync_failed_count 0.

        Callers must commit whatever else they owe *before* calling this:
        cr.savepoint() flushes on entry, before it issues SAVEPOINT, so if
        that entry flush is itself the colliding statement there is no
        savepoint to roll back to and the transaction is left aborted.
        """
        try:
            with self.env.cr.savepoint():
                self._refresh_s3_stats()
        except psycopg2.Error:
            _logger.warning(
                "S3 filestore: dashboard stats refresh failed, keeping the previous "
                "values until the next refresh", exc_info=True)
            return False
        return True

    @api.model
    def _cron_refresh_stats(self):
        self._refresh_s3_stats_safe()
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
        empty = int(icp.get_param('s3_filestore.stats_empty_count', '0') or '0')
        # Rows with no payload can never be pending and can never become
        # synced, so they are not part of the work the bar is measuring.
        # Dividing by total pinned a customer's bar at 97.5% forever over 712
        # stale res_field image variants -- and a bar that cannot reach 100%
        # is indistinguishable from one stalled by real data loss, which is
        # what made the actual incident take days to find.
        syncable = total - empty
        return {
            'total_count': total,
            'synced_count': synced,
            'pending_count': pending,
            'pending_local_count': pending_local,
            'empty_count': empty,
            'syncable_count': syncable,
            'sync_progress': (synced / syncable * 100) if syncable else 0.0,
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
            'repair_state': icp.get_param('s3_filestore.repair_state', 'idle'),
            'repair_started_at': icp.get_param('s3_filestore.repair_started_at') or False,
            'repair_finished_at': icp.get_param('s3_filestore.repair_finished_at') or False,
            'repair_failed_count': int(icp.get_param('s3_filestore.repair_failed_count', '0') or '0'),
            'repair_last_error': icp.get_param('s3_filestore.repair_last_error', ''),
            'repair_checked_count': int(icp.get_param('s3_filestore.repair_checked_count', '0') or '0'),
            'repair_fixed_count': int(icp.get_param('s3_filestore.repair_fixed_count', '0') or '0'),
            'repair_skipped_count': int(icp.get_param('s3_filestore.repair_skipped_count', '0') or '0'),
            'repair_missing_count': int(icp.get_param('s3_filestore.repair_missing_count', '0') or '0'),
            'repair_active_files': self._get_active_sync_files('s3_filestore.repair'),
            'reconcile_state': icp.get_param('s3_filestore.reconcile_state', 'idle'),
            'reconcile_started_at': icp.get_param('s3_filestore.reconcile_started_at') or False,
            'reconcile_finished_at': icp.get_param('s3_filestore.reconcile_finished_at') or False,
            'reconcile_checked_count': int(
                icp.get_param('s3_filestore.reconcile_checked_count', '0') or '0'),
            'reconcile_missing_count': int(
                icp.get_param('s3_filestore.reconcile_missing_count', '0') or '0'),
            'reconcile_orphan_count': int(
                icp.get_param('s3_filestore.reconcile_orphan_count', '0') or '0'),
            'reconcile_out_of_prefix_count': int(
                icp.get_param('s3_filestore.reconcile_out_of_prefix_count', '0') or '0'),
            'reconcile_failed_count': int(
                icp.get_param('s3_filestore.reconcile_failed_count', '0') or '0'),
            'reconcile_missing_sample': icp.get_param('s3_filestore.reconcile_missing_sample', ''),
            'reconcile_orphan_sample': icp.get_param('s3_filestore.reconcile_orphan_sample', ''),
            'reconcile_last_error': icp.get_param('s3_filestore.reconcile_last_error', ''),
            'reconcile_shared_bucket_risk': not self._get_s3_key_prefix(),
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

    def _s3_batch_read(self, fnames):
        """``{fname: bytes}`` for each distinct S3-backed ``store_fname`` in ``fnames``.

        Goes through the low-level client (``bucket.meta.client.get_object``)
        rather than ``bucket.Object(key).get()``: botocore's client is
        documented thread-safe, a boto3 resource is not, and this module
        already treats that as load-bearing -- _get_s3_bucket() caches one
        Bucket resource per cursor, and the sync dispatcher gives every
        worker thread its own cursor/bucket rather than sharing one across
        threads. Reusing the cached resource across this executor's threads
        would reintroduce exactly that hazard.
        """
        bucket = self._get_s3_bucket()
        client = bucket.meta.client

        def read_one(fname):
            key = fname[len(S3_MARKER):]
            try:
                return fname, client.get_object(Bucket=bucket.name, Key=key)['Body'].read()
            except ClientError:
                _logger.exception("Failed to read s3 key %s", key)
                raise

        with ThreadPoolExecutor(max_workers=min(len(fnames), self._get_read_concurrency())) as executor:
            return dict(executor.map(read_one, fnames))

    @api.depends('store_fname', 'db_datas')
    def _compute_raw(self):
        s3_records = self.filtered(lambda a: a.store_fname and a.store_fname.startswith(S3_MARKER))
        non_s3 = self - s3_records
        if non_s3:
            super(IrAttachment, non_s3)._compute_raw()
        if not s3_records:
            return

        by_fname = defaultdict(list)
        for attach in s3_records:
            by_fname[attach.store_fname].append(attach)
        data_by_fname = self._s3_batch_read(list(by_fname))
        for fname, attaches in by_fname.items():
            data = data_by_fname[fname]
            for attach in attaches:
                attach.raw = data

    @api.model
    def _file_read(self, fname, size=None):
        if not fname.startswith(S3_MARKER):
            # 18.0 core's _file_read() has no `size` parameter.
            data = super()._file_read(fname)
            return data[:size] if size is not None else data

        assert isinstance(self, IrAttachment)
        key = fname[len(S3_MARKER):]
        bucket = self._get_s3_bucket()
        try:
            body = bucket.Object(key).get()['Body']
            try:
                return body.read(size) if size is not None else body.read()
            finally:
                body.close()
        except ClientError:
            _logger.exception("Failed to read s3 key %s", key)
            raise

    @api.model
    def _get_s3_key(self, checksum):
        return self._get_s3_key_prefix() + checksum[:2] + '/' + checksum

    @api.model
    def _get_s3_declared_mimetypes(self, keys):
        """``{key: mimetype}`` for the keys Odoo has a usable mimetype for.

        Looked up by ``store_fname`` rather than by checksum: ir_attachment is
        indexed on store_fname (ir_attachment__store_fname_index) and not on
        checksum, and _get_s3_key() is a pure function of the checksum so the
        two are equivalent. Both core call sites have already put store_fname in
        the DB by the time _file_write() runs -- _set_attachment_data() flushes
        it explicitly, and create() writes the rows first -- and going through
        the ORM flushes anything still pending anyway, which raw SQL would miss.

        One key can back several attachments (content-addressed dedup) and they
        need not agree, so aggregate and take the most common answer. The count
        is done in SQL: a popular key (a default avatar, say) can have thousands
        of rows and none of them need to be read.
        """
        by_fname = defaultdict(dict)
        for store_fname, mimetype, count in self.sudo()._read_group(
            [('store_fname', 'in', [S3_MARKER + key for key in keys]),
             ('mimetype', 'not in', [False, '', GENERIC_MIMETYPE])],
            groupby=['store_fname', 'mimetype'],
            aggregates=['__count'],
        ):
            by_fname[store_fname][mimetype] = count
        return {
            store_fname[len(S3_MARKER):]: max(sorted(counts), key=counts.get)
            for store_fname, counts in by_fname.items()
        }

    @api.model
    def _get_s3_declared_mimetype(self, key):
        """The mimetype Odoo itself serves for the object at ``key``, or None."""
        return self._get_s3_declared_mimetypes([key]).get(key)

    @api.model
    def _get_s3_content_type(self, bin_value, key):
        """Content-Type to store on the object at ``key``.

        The declared mimetype wins unconditionally when there is one. It is
        strictly better information than a sniff -- core's _compute_mimetype()
        resolves explicit mimetype, then the filename extension, and only then
        falls back to sniffing -- and guess_mimetype() answers text/plain for
        every text format it cannot fingerprint: CSS, JS, SCSS, and any SVG that
        does not literally start with '<' (a UTF-8 BOM or a leading newline is
        enough to lose it).

        Deferring to the DB also preserves core's _check_contents() neutering,
        which forces text/plain on xml/html-like uploads from users without
        ir.ui.view write access. "Upgrading" such a row back to image/svg+xml
        because the bytes sniff that way would re-enable stored script on the
        bucket's origin.
        """
        return (
            self._get_s3_declared_mimetype(key)
            or guess_mimetype(bin_value)
            or GENERIC_MIMETYPE
        )

    @api.model
    def _get_object_cache_control(self):
        """The Cache-Control to store on objects, or '' to store none.

        Set the parameter to ``none`` to store none: ir.config_parameter
        deletes a parameter set to an empty string, which would just restore
        the default here.
        """
        icp = self.env['ir.config_parameter'].sudo()
        value = icp.get_param('s3_filestore.object_cache_control', DEFAULT_OBJECT_CACHE_CONTROL)
        value = (value or '').strip()
        return '' if value.lower() == 'none' else value

    @api.model
    def _get_s3_object_metadata(self, content_type, checksum=None):
        """put()/copy_object() kwargs for the object holding ``checksum``.

        Only content-derived facts go in Metadata. A key is shared by every
        attachment with the same bytes, and those rows can carry different
        names, so anything per-attachment (id, filename) would be wrong for all
        but one of them. The download filename is applied per request instead,
        via ResponseContentDisposition on the presigned URL.
        """
        metadata = {'odoo-mimetype': content_type}
        if checksum:
            metadata['checksum'] = checksum
        kwargs = {'ContentType': content_type, 'Metadata': metadata}
        if cache_control := self._get_object_cache_control():
            kwargs['CacheControl'] = cache_control
        return kwargs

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
        # Resolved by key rather than read off self.mimetype: this method is
        # @api.model and core calls it with self bound to a multi-record (or
        # empty) recordset, so self.mimetype would risk an ensure_one()
        # failure. R2/S3 objects with no Content-Type can't be sniffed back for
        # text formats like SVG, so it has to be set here.
        content_type = self._get_s3_content_type(bin_value, key)
        bucket.upload_fileobj(
            io.BytesIO(bin_value), key,
            ExtraArgs=self._get_s3_object_metadata(content_type, checksum),
            Config=TransferConfig(multipart_threshold=S3_MULTIPART_THRESHOLD),
        )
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
        if self.env.context.get('s3_defer_delete'):
            # Core's _set_attachment_data() deletes the old copy *before* it
            # writes the replacement. Everywhere else that ordering is
            # harmless, because the old copy is a local file and
            # _file_delete() only marks it for a GC pass that whitelists rows
            # by store_fname. Here the old copy is the S3 object itself and
            # the delete is immediate, so during a sync-back it destroys the
            # only remaining copy while the replacement is still being
            # written -- and a savepoint can restore the pointer but not the
            # object. _sync_ids() reclaims it once the row is safely written.
            return

        self._delete_s3_object_if_unreferenced(fname)

    @api.model
    def _delete_s3_object_if_unreferenced(self, fname):
        """Schedule deletion of the object behind ``fname`` for after commit.

        Deleting inline would be irreversible while the transaction is not: a
        rollback would leave the row pointing at a missing object. The check
        is repeated on a fresh cursor once the transaction has committed, so
        only committed references count.
        """
        assert isinstance(self, IrAttachment)
        dbname = self.env.cr.dbname
        delete = type(self)._s3_postcommit_delete
        self.env.cr.postcommit.add(lambda: delete(dbname, fname))

    @staticmethod
    def _s3_postcommit_delete(dbname, fname):
        key = fname[len(S3_MARKER):]
        try:
            with db_connect(dbname).cursor() as cr:
                env = api.Environment(cr, api.SUPERUSER_ID, {})
                cr.execute("SELECT COUNT(*) FROM ir_attachment WHERE store_fname = %s", [fname])
                if cr.fetchone()[0] != 0:
                    return
                env['ir.attachment']._get_s3_bucket().Object(key).delete()
        except Exception:
            # The row change is already committed; a leftover object is an
            # orphan the reconcile cron reports, not data loss.
            _logger.warning("S3 filestore: could not delete s3 key %s after commit", key, exc_info=True)

    @api.model
    def _reclaim_old_s3_object(self, env, old_fname, attach):
        """Delete the S3 object ``attach`` has just stopped pointing at.

        The counterpart to the ``s3_defer_delete`` branch in _file_delete():
        the delete core wanted to do before the write is done here instead,
        after the write succeeded and its savepoint was released. Reads
        store_fname back from the row rather than trusting the write, so a
        sync that turned out to be a no-op reclaims nothing.
        """
        if not old_fname or not old_fname.startswith(S3_MARKER):
            return
        attach.invalidate_recordset(['store_fname'])
        if attach.store_fname == old_fname:
            return
        try:
            env['ir.attachment']._delete_s3_object_if_unreferenced(old_fname)
        except Exception:
            # Best effort, and deliberately not the caller's failure: the row
            # is already written and committed, so reporting this as a sync
            # failure would mark a migrated attachment as broken and defer it.
            # An object left behind is a leak the reconciliation cron reports
            # as an orphan, not data loss.
            _logger.warning(
                "S3 filestore: could not reclaim the old object %s after syncing "
                "attachment %s", old_fname, attach.id, exc_info=True)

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

    def _s3_data_stream(self):
        """Stream the S3 object's bytes through Odoo instead of redirecting."""
        self.ensure_one()
        try:
            bin_data = self._file_read(self.store_fname)
        except ClientError:
            raise NotFound()
        stream = S3DataStream(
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

    def _to_http_stream(self):
        self.ensure_one()
        if not self.store_fname or not self.store_fname.startswith(S3_MARKER):
            return super()._to_http_stream()

        assert isinstance(self, IrAttachment)
        key = self.store_fname[len(S3_MARKER):]

        if self.env.context.get('s3_filestore_force_local'):
            # ir.binary._get_image_stream_from() asked for real bytes because a
            # resize was requested; core gives up on resizing url streams, so a
            # redirect here would silently serve the full-size original.
            #
            # SVG and WebP were exempted here until this changed, because
            # ImageProcess no-ops on both (odoo/tools/image.py sets
            # self.image = False) so downloading them in order to "resize" them
            # returns identical bytes. But the exemption meant /web/image never
            # answered with SVG/WebP bytes from this origin, only a redirect,
            # and the website editor identifies an image by the *path* of its
            # URL. Off-origin it falls back to re-downloading through Pillow,
            # which cannot read SVG; the failed read is then persisted as an
            # empty field, which core serves as placeholder.png. One redundant
            # GET is the cheaper half of that trade.
            return self._s3_data_stream()

        if (
            request
            and (self.mimetype or '').startswith('image/')
            and request.httprequest.environ.get('HTTP_SEC_FETCH_MODE') == 'cors'
        ):
            # Script fetch() (e.g. the website editor reading pixels) must be
            # same-origin: a redirect to the S3/R2 host needs CORS, and a copy
            # cached from a plain <img> load has none, so the editor fell back
            # to its placeholder image. <img> sends no-cors and still redirects.
            return self._s3_data_stream()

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
            return self._s3_data_stream()

        # Lets get_response() re-sign with a Content-Disposition once it knows
        # whether the caller asked for a download; the URL picked below is the
        # inline one.
        presign = lambda **params: self._get_s3_presigned_url(key, **params)

        # Core never sets ir.attachment.public for binary-field attachments like
        # website.logo/favicon: access for them is granted through the owning
        # record's own ACL (ir.binary._record_to_stream() only reaches here once
        # that check already passed), not through this flag. Without this they
        # fall back to short-lived presigned URLs a CDN can't cache, even though
        # every visitor is served the same bytes.
        # _s3_public_cdn_forced() only returns True for the small Kanban/Gantt/
        # avatar-widget preview fields (see _S3_PUBLIC_CDN_FORCED_FIELDS) -- it
        # can never widen this to a private document or a full-size image.
        is_public = self.public or (
            self.res_model == 'website' and self.res_field in ('logo', 'favicon')
        ) or self._s3_public_cdn_forced()

        stream = S3RedirectStream(
            mimetype=self.mimetype,
            download_name=self.name,
            etag=self.checksum,
            public=is_public,
        )
        stream.type = 'url'
        stream.presign = presign

        if is_public:
            public_url = self._get_s3_public_url(key)
            if public_url:
                stream.max_age = self._get_s3_redirect_max_age()
                stream.url = public_url
                return stream

        try:
            stream.url = presign()
        except ClientError:
            _logger.info("_to_http_stream generating presigned url for s3 key %s", key, exc_info=True)
            raise NotFound()

        stream.max_age = S3_PRESIGNED_MAX_AGE
        stream.max_age_cap = S3_PRESIGNED_MAX_AGE
        return stream
