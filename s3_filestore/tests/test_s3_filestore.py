import base64
import io
from concurrent.futures import Future
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psycopg2
import werkzeug.utils
import werkzeug.wrappers
from botocore.exceptions import ClientError
from lxml import html as lxml_html
from PIL import Image
from werkzeug.test import EnvironBuilder

import odoo.http
from odoo.exceptions import AccessError, UserError
from odoo.http import Response
from odoo.tests.common import TransactionCase

from odoo.addons.s3_filestore.models.ir_attachment import (
    S3_MULTIPART_THRESHOLD,
    S3_PRESIGNED_MAX_AGE,
    S3_SNIFF_BYTES,
)
from odoo.addons.s3_filestore.models.ir_http import _is_presigned_s3_url

WEBP_BYTES = b'RIFF' + b'\x00\x00\x00\x00' + b'WEBPVP8 ' + b'\x00' * 16
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'


class _SettledFuture(Future):
    """A real Future, already resolved, during submit().

    Subclassing Future (rather than duck-typing exception()/result()) matters
    because _dispatch_sync_chunks() waits on chunks via
    concurrent.futures.wait(), which inspects a Future's internal state
    directly and rejects anything that is not one.
    """

    def __init__(self, fn, args, kwargs):
        super().__init__()
        try:
            self.set_result(fn(*args, **kwargs))
        except Exception as exc:  # noqa: BLE001 - mirrors Future semantics
            self.set_exception(exc)


class _SequentialExecutor:
    """ThreadPoolExecutor stand-in that runs work in the calling thread.

    The fake workers in these tests reuse the test's own savepoint-backed
    cursor, which real threads must not share. Implements both map() and
    submit()/exception()/result(), since the sync and repair dispatchers use
    the latter.
    """

    def __init__(self, max_workers=None):
        self.max_workers = max_workers

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def map(self, fn, iterable):
        return [fn(x) for x in iterable]

    def submit(self, fn, *args, **kwargs):
        return _SettledFuture(fn, args, kwargs)

    def shutdown(self, wait=True, **kwargs):
        pass


class TestS3Filestore(TransactionCase):

    def setUp(self):
        super().setUp()
        # cr.cache lives on the cursor, not the savepoint TransactionCase
        # rolls back between tests, so a bucket cached by _get_s3_bucket() in
        # one test would otherwise leak into the next test on the same class.
        self.env.cr.cache.pop('s3_filestore_bucket', None)
        self.icp = self.env['ir.config_parameter'].sudo()
        self.icp.set_param('ir_attachment.location', 's3')
        self.icp.set_param('s3_filestore.bucket_name', 'test-bucket')
        # This instance may itself be neutralized; tests must control this
        # parameter explicitly rather than inherit whatever the live DB has.
        self.icp.set_param('database.is_neutralized', False)
        # Same reasoning: a live DB usually has no public URL configured, but
        # tests that want one set it themselves; make sure none leaks in.
        self.icp.set_param('s3_filestore.public_url', '')
        self.icp.set_param('s3_filestore.public_max_age', '')
        self.addCleanup(self.icp.set_param, 'ir_attachment.location', 'file')

    def _run_postcommit(self):
        """Run the callbacks _file_delete() deferred to commit.

        A TransactionCase never commits, so without this the reclaim simply
        never happens. The callback also opens its own cursor on purpose --
        it has to read committed state to count references honestly -- and a
        fresh cursor would see none of the rows a test just created, so it is
        pointed back at the test cursor here. The wrapper keeps that cursor
        open: Cursor.__exit__ would close the one the test still needs.
        """
        cr = self.env.cr

        class _KeepOpen:
            def __enter__(self):
                return cr

            def __exit__(self, *args):
                return False

        with patch('odoo.addons.s3_filestore.models.ir_attachment.db_connect') as connect:
            connect.return_value.cursor.return_value = _KeepOpen()
            cr.postcommit.run()

    def _patch_bucket(self):
        store = {}
        content_types = {}
        # Every kwarg the object was last written with, so tests can assert on
        # CacheControl/Metadata without another mock.
        metadata = {}

        def record(key, kwargs):
            metadata[key] = dict(kwargs)
            content_types[key] = kwargs.get('ContentType')

        def fake_object(key):
            obj = MagicMock()
            obj.put.side_effect = lambda Body, **kwargs: (
                store.__setitem__(key, Body),
                record(key, kwargs),
            )

            def fake_get(Range=None):
                data = store[key]
                if Range:
                    start, end = Range.split('=', 1)[1].split('-')
                    data = data[int(start):int(end) + 1]
                return {'Body': MagicMock(read=lambda: data)}
            obj.get.side_effect = fake_get
            obj.delete.side_effect = lambda: (store.pop(key, None), metadata.pop(key, None))
            return obj

        def fake_head_object(Bucket, Key):
            if Key not in store:
                raise ClientError({'Error': {'Code': '404'}}, 'HeadObject')
            head = dict(metadata.get(Key) or {})
            head.setdefault('Metadata', {})
            return head

        def fake_copy_object(Bucket, Key, CopySource, MetadataDirective, **kwargs):
            assert MetadataDirective == 'REPLACE', MetadataDirective
            assert CopySource == {'Bucket': Bucket, 'Key': Key}, CopySource
            record(Key, kwargs)

        class _FakeObjectCollection:
            """bucket.objects.filter(...) over the same dict the puts go into.

            Snapshots on iteration rather than on construction, so a test can
            write objects after building the collection, and sorts bytewise,
            because that is what ListObjects guarantees and what the
            reconciliation merge relies on.
            """

            def __init__(self, params=None, max_items=None):
                self._params = dict(params or {})
                self._max_items = max_items

            def filter(self, **kwargs):
                return _FakeObjectCollection({**self._params, **kwargs}, self._max_items)

            def page_size(self, count):     # MaxKeys; the fake has no pages
                return self

            def limit(self, count):
                return _FakeObjectCollection(self._params, count)

            def __iter__(self):
                prefix = self._params.get('Prefix') or ''
                marker = self._params.get('Marker') or ''
                keys = sorted(k for k in store if k.startswith(prefix) and k > marker)
                if self._max_items is not None:
                    keys = keys[:self._max_items]
                for key in keys:
                    yield SimpleNamespace(key=key, size=len(store[key] or b''))

        def fake_upload_fileobj(Fileobj, Key, ExtraArgs=None, Config=None):
            store[Key] = Fileobj.read()
            record(Key, ExtraArgs or {})

        bucket = MagicMock()
        bucket.name = 'test-bucket'
        bucket.Object.side_effect = fake_object
        bucket.upload_fileobj.side_effect = fake_upload_fileobj
        bucket.objects = MagicMock()
        bucket.objects.filter.side_effect = lambda **kw: _FakeObjectCollection(kw)
        bucket.objects.all.side_effect = lambda: _FakeObjectCollection()
        bucket.content_types = content_types
        bucket.object_metadata = metadata
        bucket.meta.client.head_object.side_effect = fake_head_object
        bucket.meta.client.copy_object.side_effect = fake_copy_object
        # Shaped like a real SigV4 presigned URL (carries X-Amz-Signature=) so
        # _is_presigned_s3_url() (models/ir_http.py) tells it apart from a
        # plain public/CDN URL the same way it would for the real thing.
        bucket.meta.client.generate_presigned_url.side_effect = (
            lambda ClientMethod, Params, ExpiresIn:
                'https://test-bucket.s3.amazonaws.com/%s'
                '?X-Amz-Signature=fake&X-Amz-Expires=%s' % (Params['Key'], ExpiresIn))

        patcher = patch.object(type(self.env['ir.attachment']), '_get_s3_bucket', return_value=bucket)
        patcher.start()
        self.addCleanup(patcher.stop)
        return bucket, store

    def _create_local_attachment(self, name, content):
        self.icp.set_param('ir_attachment.location', 'file')
        attach = self.env['ir.attachment'].create({'name': name, 'raw': content})
        self.icp.set_param('ir_attachment.location', 's3')
        return attach

    def _png_bytes(self, size=(400, 300)):
        buf = io.BytesIO()
        Image.new('RGB', size, (255, 0, 0)).save(buf, 'PNG')
        return buf.getvalue()

    def _public_image(self, raw=None, mimetype='image/png', name='img.png'):
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        return self.env['ir.attachment'].create({
            'name': name,
            'raw': self._png_bytes() if raw is None else raw,
            'mimetype': mimetype,
            'public': True,
        })

    def _cdn_url_for(self, attach):
        return self.env['ir.attachment']._get_s3_public_url(
            attach.store_fname[len('s3://'):])

    @contextmanager
    def _mock_request(self):
        """Push a minimal request onto the real stack.

        odoo.http.request is a LocalStack proxy; pushing is the only way to
        make it resolve for code under test that calls request.redirect()/
        request.make_response() (models/ir_http.py's _response_by_status()
        and core's own _content_image_get_response()/_binary_set_headers()).
        db=False routes redirect() through plain werkzeug.utils.redirect()
        rather than through request.registry, which this fake does not have.
        The environ has to be a real WSGI one: _binary_set_headers() reads
        the If-None-Match header off it.
        """
        environ = EnvironBuilder(path='/web/image/1').get_environ()
        httprequest = werkzeug.wrappers.Request(environ)
        httprequest.args = {}

        class FakeRequest:
            db = False
            endpoint = None

            def redirect(self, location, code=303, local=True):
                return werkzeug.utils.redirect(location, code, Response=Response)

            def make_response(self, data, headers=None, cookies=None):
                return Response(data, headers=headers)

        req = FakeRequest()
        req.httprequest = httprequest
        odoo.http._request_stack.push(req)
        try:
            yield req
        finally:
            odoo.http._request_stack.pop()

    # -- pending-attachment selection (raw SQL rewrite) ----------------------

    def test_get_pending_s3_ids_ignores_a_stale_file_size(self):
        """The guard must test the payload, not a cached integer describing it.

        This is the exact production shape: an empty bytea with a non-zero
        file_size left over from when the row did hold content. A domain of
        ('db_datas', '!=', False) + ('file_size', '>', 0) matches it (an empty
        bytea is not NULL, and file_size disagrees with the payload), so the
        row would be rewritten to nothing and selected again forever.
        """
        attach = self._create_local_attachment('stale', b'')
        self.env.cr.execute(
            "UPDATE ir_attachment SET db_datas = ''::bytea, file_size = 9168 WHERE id = %s",
            [attach.id])
        attach.invalidate_cache(ids=attach.ids)
        self.assertEqual(attach.file_size, 9168)

        pending = self.env['ir.attachment']._get_pending_s3_ids(1000)
        self.assertNotIn(attach.id, pending)

    def test_get_pending_s3_ids_excludes_zero_byte_payloads(self):
        attach = self._create_local_attachment('empty', b'')
        self.assertEqual(attach.file_size, 0)
        self.assertFalse(attach.store_fname)

        pending = self.env['ir.attachment']._get_pending_s3_ids(1000)
        self.assertNotIn(attach.id, pending)

    def test_get_pending_s3_ids_includes_a_real_payload(self):
        attach = self._create_local_attachment('real', b'some content')
        pending = self.env['ir.attachment']._get_pending_s3_ids(1000)
        self.assertIn(attach.id, pending)

    def test_get_pending_s3_ids_honors_exclude_ids(self):
        attach = self._create_local_attachment('real', b'some content')
        pending = self.env['ir.attachment']._get_pending_s3_ids(1000, exclude_ids={attach.id})
        self.assertNotIn(attach.id, pending)

    def test_get_pending_local_ids_matches_s3_attachments(self):
        self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'data'})
        self.assertTrue(attach.store_fname.startswith('s3://'))
        pending = self.env['ir.attachment']._get_pending_local_ids(1000)
        self.assertIn(attach.id, pending)

    # -- storage backend ------------------------------------------------------

    def test_file_write_read_roundtrip(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'hello world', 'deadbeef')
        self.assertTrue(fname.startswith('s3://'))
        self.assertEqual(Attachment._file_read(fname), b'hello world')

    def test_file_write_uses_multipart_above_threshold(self):
        bucket, _store = self._patch_bucket()
        self.env['ir.attachment']._file_write(b'hello world', 'deadbeef')
        config = bucket.upload_fileobj.call_args.kwargs['Config']
        self.assertEqual(config.multipart_threshold, S3_MULTIPART_THRESHOLD)

    def test_s3_sniff_bytes_reads_only_the_header(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'x' * (S3_SNIFF_BYTES * 2), 'deadbeef')
        key = fname[len('s3://'):]
        self.assertEqual(len(Attachment._s3_sniff_bytes(key)), S3_SNIFF_BYTES)

    def test_file_write_sets_content_type_for_svg(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(
            b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>', 'deadbeef')
        key = fname[len('s3://'):]
        self.assertEqual(bucket.content_types[key], 'image/svg+xml')

    def test_file_write_sets_content_type_for_png(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        png_bytes = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
        fname = Attachment._file_write(png_bytes, 'deadbeef')
        key = fname[len('s3://'):]
        self.assertEqual(bucket.content_types[key], 'image/png')

    def test_file_write_sets_content_type_from_declared_mimetype_for_webp(self):
        """15.0's guess_mimetype() (unlike a magic-backed one) does not
        fingerprint WEBP and falls back to octet-stream, so a WEBP upload
        needs a declared mimetype to get the right Content-Type -- exactly
        the case _get_s3_content_type()'s declared-mimetype-wins-first
        ordering exists for."""
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({'name': 'a.webp', 'raw': WEBP_BYTES, 'mimetype': 'image/webp'})
        key = attach.store_fname[len('s3://'):]
        self.assertEqual(Attachment._get_s3_content_type(WEBP_BYTES, key), 'image/webp')

    def test_content_type_uses_declared_mimetype_for_unsniffable_svg(self):
        """guess_mimetype() answers text/plain for an SVG missing a leading '<'."""
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        data = b'\n<svg xmlns="http://www.w3.org/2000/svg"/>'
        attach = Attachment.create({'name': 'a.svg', 'raw': data, 'mimetype': 'image/svg+xml'})
        key = attach.store_fname[len('s3://'):]
        content_type = Attachment._get_s3_content_type(data, key)
        self.assertEqual(content_type, 'image/svg+xml')

    def test_content_type_falls_back_to_sniff_without_a_row(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        content_type = Attachment._get_s3_content_type(SVG_BYTES, 'ab/' + 'c' * 40)
        self.assertEqual(content_type, 'image/svg+xml')

    def test_content_type_falls_back_to_octet_stream(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        content_type = Attachment._get_s3_content_type(b'\x00\x01\x02', 'ab/' + 'd' * 40)
        self.assertEqual(content_type, 'application/octet-stream')

    def test_declared_mimetype_picks_majority_for_a_shared_key(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'shared content', 'deadbeef')
        key = fname[len('s3://'):]
        # Three rows sharing the same content-addressed key (store_fname/
        # checksum aren't settable through create()/write(), core always
        # recomputes them from raw/datas -- so point them at the shared key
        # directly in SQL), two agreeing on a mimetype.
        a = Attachment.create({'name': 'a', 'mimetype': 'image/png'})
        b = Attachment.create({'name': 'b', 'mimetype': 'image/png'})
        c = Attachment.create({'name': 'c', 'mimetype': 'text/plain'})
        self.env.cr.execute(
            "UPDATE ir_attachment SET store_fname = %s, checksum = %s WHERE id IN %s",
            [fname, 'deadbeef', tuple((a + b + c).ids)])
        self.assertEqual(Attachment._get_s3_declared_mimetype(key), 'image/png')

    def test_file_write_sets_cache_control_and_metadata(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'hello', 'deadbeef')
        key = fname[len('s3://'):]
        self.assertEqual(
            bucket.object_metadata[key]['CacheControl'], 'public, max-age=31536000, immutable')
        self.assertEqual(bucket.object_metadata[key]['Metadata']['checksum'], 'deadbeef')

    def test_cache_control_is_configurable_and_omittable(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.object_cache_control', 'none')
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'hello', 'deadbeef')
        key = fname[len('s3://'):]
        self.assertNotIn('CacheControl', bucket.object_metadata[key])

    def test_file_read_raises_on_client_error(self):
        bucket, _ = self._patch_bucket()
        bucket.Object.side_effect = ClientError({'Error': {'Code': '500'}}, 'GetObject')
        with self.assertRaises(ClientError):
            self.env['ir.attachment']._file_read('s3://ab/' + 'e' * 40)

    def test_file_delete_refcount(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        a1 = Attachment.create({'name': 'a', 'raw': b'shared'})
        a2 = Attachment.create({'name': 'b', 'raw': b'shared'})
        key = a1.store_fname[len('s3://'):]
        self.assertIn(key, store)
        a1.unlink()
        self._run_postcommit()
        self.assertIn(key, store, "still referenced by a2, must not be deleted")
        a2.unlink()
        self._run_postcommit()
        self.assertNotIn(key, store)

    def test_file_delete_is_deferred_until_commit(self):
        """An uncommitted unlink must leave the object alone.

        The row can still come back -- anything later in the transaction may
        raise -- and unlike the local filestore, which only marks a file for a
        later GC pass, the S3 delete cannot be undone.
        """
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'data'})
        key = attach.store_fname[len('s3://'):]
        attach.unlink()
        self.assertIn(key, store, "must survive until the transaction commits")
        self._run_postcommit()
        self.assertNotIn(key, store)

    def test_missing_bucket_config_raises_user_error(self):
        self.icp.set_param('s3_filestore.bucket_name', '')
        with patch('odoo.addons.s3_filestore.models.ir_attachment.boto3', MagicMock()):
            with self.assertRaises(UserError):
                self.env['ir.attachment']._get_s3_bucket()

    def test_get_s3_bucket_is_cached_per_cursor(self):
        with patch('odoo.addons.s3_filestore.models.ir_attachment.boto3') as mock_boto3:
            mock_boto3.session.Session.return_value.resource.return_value.Bucket.return_value = MagicMock()
            b1 = self.env['ir.attachment']._get_s3_bucket()
            b2 = self.env['ir.attachment']._get_s3_bucket()
            self.assertIs(b1, b2)
            mock_boto3.session.Session.assert_called_once()

    # -- neutralization guards ------------------------------------------------

    def test_storage_returns_file_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', True)
        self.assertEqual(self.env['ir.attachment']._storage(), 'file')

    def test_file_write_falls_back_to_local_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', True)
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'data'})
        self.assertFalse(attach.store_fname.startswith('s3://'))

    def test_file_delete_skipped_when_neutralized(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'data'})
        key = attach.store_fname[len('s3://'):]
        self.icp.set_param('database.is_neutralized', True)
        attach.unlink()
        self.assertIn(key, store)

    def test_ensure_s3_cors_blocked_when_neutralized(self):
        self._patch_bucket()
        self.icp.set_param('database.is_neutralized', True)
        with self.assertRaises(UserError):
            self.env['ir.attachment']._ensure_s3_cors()

    def test_trigger_s3_sync_blocked_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', True)
        with self.assertRaises(UserError):
            self.env['ir.attachment'].trigger_s3_sync()

    def test_cron_sync_to_s3_neutralized_sets_blocked_state_without_raising(self):
        self.icp.set_param('database.is_neutralized', True)
        self.env['ir.attachment']._cron_sync_to_s3()
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'blocked')

    # -- sync crons -------------------------------------------------------

    def test_sync_batch_to_s3_migrates_pending_attachments(self):
        self._patch_bucket()
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(3)]
        # _sync_batch_to_s3() returns whether the caller should call it again
        # (there was pending work to check for, not necessarily any left);
        # looping until False is the documented usage.
        while self.env['ir.attachment']._sync_batch_to_s3(batch_size=100):
            pass
        for att in atts:
            att.invalidate_cache(ids=att.ids)
            self.assertTrue(att.store_fname.startswith('s3://'))
            self.assertEqual(att.raw, att._file_read(att.store_fname))

    def test_cron_sync_to_s3_migrates_pending_attachments(self):
        self._patch_bucket()
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(3)]
        ids = {a.id for a in atts}
        Attachment = type(self.env['ir.attachment'])
        original = Attachment._get_pending_s3_ids

        def scoped(model_self, batch_size, exclude_ids=()):
            return [i for i in original(model_self, batch_size, exclude_ids) if i in ids]

        with patch.object(Attachment, '_get_pending_s3_ids', autospec=True, side_effect=scoped), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()

        for att in atts:
            att.invalidate_cache(ids=att.ids)
            self.assertTrue(att.store_fname.startswith('s3://'))
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')

    def test_cron_sync_to_s3_continues_after_failure(self):
        self._patch_bucket()
        bad = self._create_local_attachment('bad', b'bad content')
        good = self._create_local_attachment('good', b'good content')
        ids = {bad.id, good.id}
        Attachment = type(self.env['ir.attachment'])
        real_write = Attachment._file_write

        def failing_write(model_self, bin_value, checksum):
            if bin_value == b'bad content':
                raise ClientError({'Error': {'Code': '500'}}, 'PutObject')
            return real_write(model_self, bin_value, checksum)

        original = Attachment._get_pending_s3_ids

        def scoped(model_self, batch_size, exclude_ids=()):
            return [i for i in original(model_self, batch_size, exclude_ids) if i in ids]

        with patch.object(Attachment, '_get_pending_s3_ids', autospec=True, side_effect=scoped), \
                patch.object(Attachment, '_file_write', autospec=True, side_effect=failing_write), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()

        good.invalidate_cache(ids=good.ids)
        bad.invalidate_cache(ids=bad.ids)
        self.assertTrue(good.store_fname.startswith('s3://'))
        self.assertFalse(bad.store_fname.startswith('s3://'))
        self.assertEqual(self.icp.get_param('s3_filestore.sync_failed_count'), '1')

    def test_trigger_s3_sync_triggers_cron_not_inline(self):
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_sync()
        mock_trigger.assert_called_once()
        self.assertFalse(result['already_running'])
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'running')

    def test_trigger_s3_sync_blocked_while_running_and_fresh(self):
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger'):
            self.env['ir.attachment'].trigger_s3_sync()
            result = self.env['ir.attachment'].trigger_s3_sync()
        self.assertTrue(result['already_running'])

    def test_trigger_s3_sync_rejects_an_archived_cron(self):
        """An undeliverable trigger must fail loudly and leave no state behind.

        ir.cron._trigger() silently discards the request when the cron is
        archived, so without this guard the dashboard reports success, nothing
        runs, and sync_state is left at 'running' -- which then makes every
        retry return already_running until it goes stale an hour later.
        """
        self.env.ref('s3_filestore.ir_cron_sync_to_s3').sudo().active = False
        before = self.icp.get_param('s3_filestore.sync_state')
        with self.assertRaises(UserError):
            self.env['ir.attachment'].trigger_s3_sync()
        self.assertEqual(
            self.icp.get_param('s3_filestore.sync_state'), before,
            "a refused trigger must not leave the sync wedged at 'running'")

    def test_refresh_s3_stats_now_runs_inline(self):
        """Stats must not depend on a cron: they are what diagnoses a dead cron."""
        self.env.ref('s3_filestore.ir_cron_refresh_stats').sudo().active = False
        self.icp.set_param('s3_filestore.stats_total_count', '999')
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            self.env['ir.attachment'].refresh_s3_stats_now()
        mock_trigger.assert_not_called()
        self.assertNotEqual(self.icp.get_param('s3_filestore.stats_total_count'), '999')

    def test_get_s3_sync_status_requires_group_system(self):
        user = self.env['res.users'].create({
            'name': 'nobody', 'login': 'nobody_s3_test', 'groups_id': [(6, 0, [])]})
        with self.assertRaises(AccessError):
            self.env['ir.attachment'].with_user(user).get_s3_sync_status()

    def test_dispatch_sync_chunks_keeps_siblings_when_one_worker_raises(self):
        """One worker's exception must not discard the others' results."""
        def worker(dbname, uid, context, ids, slot):
            if slot == 0:
                raise RuntimeError("boom")
            return [(i, 'failed %s' % i) for i in ids], list(ids)

        with patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor',
                   _SequentialExecutor):
            failures, skipped = self.env['ir.attachment']._dispatch_sync_chunks(
                [1, 2, 3, 4], 2, worker)

        # Striping [1,2,3,4] across 2 slots gives slot 0 = [1,3], slot 1 = [2,4].
        self.assertEqual(sorted(i for i, _ in failures), [1, 2, 3, 4])
        self.assertIn('boom', dict(failures)[1])
        self.assertEqual(sorted(skipped), [2, 4])

    def test_dispatch_sync_chunks_abandons_a_slot_that_times_out(self):
        self.icp.set_param('s3_filestore.sync_chunk_timeout', '0')

        class HangingExecutor:
            def __init__(self, max_workers=None):
                pass

            def submit(self, fn, *args, **kwargs):
                return Future()  # never resolved: this is the hang

            def shutdown(self, wait=True, **kwargs):
                pass

        def worker(dbname, uid, context, ids, slot):
            self.fail("a hung slot's worker result must not be waited on")

        with patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', HangingExecutor):
            failures, skipped = self.env['ir.attachment']._dispatch_sync_chunks(
                [1, 2, 3, 4], 2, worker)

        self.assertEqual(sorted(i for i, _ in failures), [1, 2, 3, 4])
        self.assertIn('timed out', dict(failures)[1])
        self.assertEqual(skipped, [])

    def test_run_sync_chunk_turns_a_serialization_failure_into_retryable_failures(self):
        with patch('odoo.addons.s3_filestore.models.ir_attachment.db_connect',
                   side_effect=psycopg2.errors.SerializationFailure("concurrent update")):
            failures, skipped = self.env['ir.attachment']._run_sync_chunk(
                'somedb', self.env.uid, {}, [11, 22], 0,
                's3_filestore.sync', '_sync_ids_to_s3')

        self.assertEqual(sorted(i for i, _ in failures), [11, 22])
        self.assertEqual(skipped, [])

    def test_get_sync_chunk_timeout_defaults_to_900(self):
        self.assertEqual(self.env['ir.attachment']._get_sync_chunk_timeout(), 900)

    def test_get_sync_concurrency_is_capped_at_8(self):
        self.icp.set_param('s3_filestore.sync_concurrency', '99')
        self.assertEqual(self.env['ir.attachment']._get_sync_concurrency(), 8)

    def test_cron_sync_to_s3_reschedules_on_cpu_budget(self):
        self._patch_bucket()
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(5)]
        ids = {a.id for a in atts}
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        Attachment = type(self.env['ir.attachment'])
        original = Attachment._get_pending_s3_ids
        cpu_values = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])

        def scoped(model_self, batch_size, exclude_ids=()):
            return [i for i in original(model_self, batch_size, exclude_ids) if i in ids]

        def fake_cpu_time(model_self):
            return next(cpu_values)

        with patch.object(Attachment, '_get_pending_s3_ids', autospec=True, side_effect=scoped), \
                patch.object(Attachment, '_get_process_cpu_time', autospec=True, side_effect=fake_cpu_time), \
                patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3(batch_size=1, cpu_budget=0.5)

        mock_trigger.assert_called_once()
        for att in atts:
            att.invalidate_cache(ids=att.ids)
        synced = sum(1 for a in atts if a.store_fname and a.store_fname.startswith('s3://'))
        self.assertEqual(synced, 1)

    def test_cron_sync_to_s3_steps_over_non_convergent_rows(self):
        """A batch that cannot converge is recorded and stepped over rather
        than ending the run, or every row below it would be stranded."""
        self._patch_bucket()
        stuck = self._create_local_attachment('stuck', b'stuck content')
        good = self._create_local_attachment('good', b'good content')
        ids = {stuck.id, good.id}

        Attachment = type(self.env['ir.attachment'])
        real_sync = Attachment._sync_ids_to_s3
        original = Attachment._get_pending_s3_ids

        def scoped(model_self, batch_size, exclude_ids=()):
            return [i for i in original(model_self, batch_size, exclude_ids) if i in ids]

        def sync_all_but_stuck(model_self, env, ids_, on_progress=None):
            movable = [i for i in ids_ if i != stuck.id]
            failures, skipped = real_sync(model_self, env, movable, on_progress=on_progress)
            if stuck.id in ids_:
                failures = failures + [(stuck.id, 'stuck')]
            return failures, skipped

        with patch.object(Attachment, '_get_pending_s3_ids', autospec=True, side_effect=scoped), \
                patch.object(Attachment, '_sync_ids_to_s3', autospec=True, side_effect=sync_all_but_stuck), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()

        good.invalidate_cache(ids=good.ids)
        self.assertTrue(good.store_fname.startswith('s3://'))
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')

    def test_sync_batch_from_s3_migrates_attachment_to_local(self):
        self._patch_bucket()
        self.icp.set_param('ir_attachment.location', 's3')
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'content'})
        self.assertTrue(attach.store_fname.startswith('s3://'))
        self.icp.set_param('ir_attachment.location', 'file')

        while self.env['ir.attachment']._sync_batch_from_s3(batch_size=100):
            pass
        attach.invalidate_cache(ids=attach.ids)
        self.assertFalse(attach.store_fname and attach.store_fname.startswith('s3://'))
        self.assertEqual(attach.raw, b'content')

    def test_cron_sync_back_idle_when_storage_is_s3(self):
        self.env['ir.attachment']._cron_sync_from_s3()
        self.assertEqual(self.icp.get_param('s3_filestore.sync_back_state'), 'idle')

    def test_trigger_s3_sync_back_rejected_when_storage_is_s3(self):
        with self.assertRaises(UserError):
            self.env['ir.attachment'].trigger_s3_sync_back()

    def test_sync_runs_without_triggering_documents_recomputes(self):
        """_SYNC_CONTEXT is applied so a storage move is not treated as a
        content change (relevant when the `documents` module is installed)."""
        self._patch_bucket()
        attach = self._create_local_attachment('a', b'content')
        Attachment = type(self.env['ir.attachment'])
        original_write = Attachment.write
        seen_context = {}

        def spy_write(self, vals):
            seen_context['no_document'] = self.env.context.get('no_document')
            seen_context['tracking_disable'] = self.env.context.get('tracking_disable')
            return original_write(self, vals)

        with patch.object(Attachment, 'write', autospec=True, side_effect=spy_write):
            self.env['ir.attachment']._sync_ids_to_s3(self.env, [attach.id])

        self.assertTrue(seen_context.get('no_document'))
        self.assertTrue(seen_context.get('tracking_disable'))

    # -- metadata repair --------------------------------------------------

    def test_repair_rewrites_wrong_content_type_without_moving_bytes(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        key = fname[len('s3://'):]
        bucket.object_metadata[key]['ContentType'] = 'text/plain'
        content_types = dict(bucket.content_types)
        content_types[key] = 'text/plain'
        bucket.content_types.update(content_types)

        result = Attachment._repair_s3_object_metadata(key)
        self.assertEqual(result, 'fixed')
        self.assertEqual(bucket.object_metadata[key]['ContentType'], 'image/svg+xml')
        self.assertEqual(store[key], SVG_BYTES, "bytes must not be re-uploaded")

    def test_repair_is_a_noop_when_metadata_already_matches(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        key = fname[len('s3://'):]
        result = Attachment._repair_s3_object_metadata(key)
        self.assertEqual(result, 'unchanged')

    def test_repair_counts_a_missing_object_as_missing_not_skipped_or_failed(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        batch = [(1, 's3://ab/' + 'f' * 40)]
        fixed, skipped, missing, failures = Attachment._repair_keys(self.env, batch, {})
        self.assertEqual((fixed, skipped, missing, failures), (0, 0, 1, []))

    def test_repair_skips_an_object_too_large_to_copy(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'x', 'deadbeef')
        key = fname[len('s3://'):]
        real_head = bucket.meta.client.head_object.side_effect

        def big_head(Bucket, Key):
            head = real_head(Bucket, Key)
            head['ContentLength'] = 6 * 1024 ** 3
            return head
        bucket.meta.client.head_object.side_effect = big_head
        self.assertEqual(Attachment._repair_s3_object_metadata(key), 'skipped')

    def test_repair_sniffs_at_most_the_header_bytes(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES + b'x' * S3_SNIFF_BYTES, 'deadbeef')
        key = fname[len('s3://'):]

        sniffed = Attachment._s3_sniff_bytes(key)
        self.assertEqual(len(sniffed), S3_SNIFF_BYTES)

    def test_repair_trusts_an_informative_stored_content_type(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        key = fname[len('s3://'):]

        bucket.Object.reset_mock()
        desired = Attachment._get_desired_s3_metadata(key, current_content_type='image/svg+xml')
        bucket.Object.assert_not_called()
        self.assertEqual(desired['ContentType'], 'image/svg+xml')

    def test_repair_idle_when_storage_is_not_s3(self):
        self.icp.set_param('ir_attachment.location', 'file')
        self.env['ir.attachment']._cron_repair_s3_metadata()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'idle')

    def test_repair_blocked_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', True)
        self.env['ir.attachment']._cron_repair_s3_metadata()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'blocked')

    def test_repair_sets_s3_synced_when_legacy_local_file_is_gone_but_object_exists_on_s3(self):
        import os
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = self._create_local_attachment('legacy', b'legacy content')
        checksum = attach.checksum
        key = Attachment._get_s3_key(checksum)
        store[key] = b'legacy content'
        # Simulate the dangling-pointer case _repair_synced_flags() targets:
        # the local file behind the (still local-looking) store_fname is gone,
        # but the same content already made it to S3 under another row.
        os.remove(attach._full_path(attach.store_fname))
        self.assertFalse(attach.s3_synced)
        Attachment._repair_synced_flags(self.env, [(attach.id, attach.store_fname, checksum)])
        attach.invalidate_cache(ids=attach.ids)
        self.assertTrue(attach.s3_synced)

    # -- reconciliation -----------------------------------------------------

    def _diff(self, db_keys, s3_keys, prefix='', db_done=True, s3_done=True):
        return self.env['ir.attachment']._diff_key_windows(
            db_keys, s3_keys, prefix, db_done, s3_done)

    def test_diff_key_windows_reports_a_db_key_with_no_object(self):
        missing, orphans, outside, boundary = self._diff(['a/1', 'a/2'], ['a/1'])
        self.assertEqual(missing, ['a/2'])
        self.assertEqual(orphans, [])
        self.assertEqual(outside, [])
        self.assertIsNone(boundary)

    def test_diff_key_windows_reports_an_object_with_no_db_key(self):
        missing, orphans, _outside, _boundary = self._diff(['a/1'], ['a/1', 'a/2'])
        self.assertEqual(missing, [])
        self.assertEqual(orphans, ['a/2'])

    def test_diff_key_windows_emits_no_verdict_past_the_boundary(self):
        missing, orphans, _outside, boundary = self._diff(
            ['a/1', 'a/9'], ['a/1', 'a/2'], db_done=True, s3_done=False)
        self.assertEqual(boundary, 'a/2')
        self.assertEqual(missing, [], "a/9 is past the boundary and must not be judged")
        self.assertEqual(orphans, ['a/2'])

    def test_diff_key_windows_counts_a_key_outside_the_current_prefix_separately(self):
        missing, orphans, outside, _boundary = self._diff(
            ['old/1', 'new/1'], ['new/1'], prefix='new/')
        self.assertEqual(outside, ['old/1'])
        self.assertEqual(missing, [])
        self.assertEqual(orphans, [])

    def test_diff_key_windows_boundary_is_none_only_when_both_sides_are_exhausted(self):
        self.assertIsNone(self._diff(['a/1'], ['a/1'])[3])
        self.assertEqual(self._diff(['a/1'], ['a/1'], db_done=False)[3], 'a/1')
        self.assertEqual(self._diff(['a/1'], ['a/2'], s3_done=False)[3], 'a/2')

    def _seed_bucket_from_db(self, store):
        self.env.cr.execute(
            "SELECT DISTINCT store_fname FROM ir_attachment WHERE store_fname LIKE 's3://%'")
        for (fname,) in self.env.cr.fetchall():
            store.setdefault(fname[len('s3://'):], b'x')

    def _run_reconcile(self, **kwargs):
        with patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_reconcile_s3(**kwargs)

    def _reconcile_count(self, name):
        return self.env['ir.attachment'].get_s3_sync_status()['reconcile_%s_count' % name]

    def test_reconcile_reports_a_pointer_whose_object_is_absent(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'gone.txt', 'raw': b'gone'})
        self._seed_bucket_from_db(store)
        key = attach.store_fname[len('s3://'):]
        store.pop(key)

        self._run_reconcile()

        self.assertEqual(self._reconcile_count('missing'), 1)
        sample = self.icp.get_param('s3_filestore.reconcile_missing_sample')
        self.assertIn(key, sample)
        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'done')

    def test_reconcile_reports_an_object_with_no_attachment_row(self):
        bucket, store = self._patch_bucket()
        self._seed_bucket_from_db(store)
        orphan_key = 'ab/' + 'a' * 40
        store[orphan_key] = b'nobody references me'

        self._run_reconcile()

        self.assertEqual(self._reconcile_count('orphan'), 1)
        self.assertIn(orphan_key, self.icp.get_param('s3_filestore.reconcile_orphan_sample'))

    def test_reconcile_never_deletes_an_orphan(self):
        bucket, store = self._patch_bucket()
        self._seed_bucket_from_db(store)
        orphan_key = 'ab/' + 'b' * 40
        store[orphan_key] = b'do not delete me'

        self._run_reconcile()

        self.assertIn(orphan_key, store)

    def test_reconcile_confirms_a_missing_candidate_with_head_object(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'late.txt', 'raw': b'late'})
        self._seed_bucket_from_db(store)
        key = attach.store_fname[len('s3://'):]

        Attachment = type(self.env['ir.attachment'])
        original_list = Attachment._get_reconcile_s3_keys

        def listing_without_the_late_key(records, after_key, limit):
            return [k for k in original_list(records, after_key, limit) if k != key]

        with patch.object(Attachment, '_get_reconcile_s3_keys', autospec=True,
                          side_effect=listing_without_the_late_key):
            self._run_reconcile()

        self.assertEqual(self._reconcile_count('missing'), 0)

    def test_reconcile_honours_the_key_prefix(self):
        bucket, store = self._patch_bucket()
        self.icp.set_param('s3_filestore.key_prefix', 'prod')
        self._seed_bucket_from_db(store)
        store['other/' + 'c' * 40] = b'outside prefix'

        self._run_reconcile()

        self.assertEqual(self._reconcile_count('orphan'), 0)

    def test_reconcile_idle_when_no_bucket_is_configured(self):
        self.icp.set_param('s3_filestore.bucket_name', '')
        with patch('odoo.addons.s3_filestore.models.ir_attachment.boto3', MagicMock()):
            self._run_reconcile()
        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'idle')

    def test_reconcile_blocked_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', True)
        self._run_reconcile()
        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'blocked')

    def test_trigger_s3_reconcile_requires_group_system(self):
        user = self.env['res.users'].create({
            'name': 'nobody2', 'login': 'nobody_s3_test2', 'groups_id': [(6, 0, [])]})
        with self.assertRaises(AccessError):
            self.env['ir.attachment'].with_user(user).trigger_s3_reconcile()

    # -- dashboard stats ------------------------------------------------------

    def test_refresh_s3_stats_populates_config_parameters(self):
        self._patch_bucket()
        self._create_local_attachment('a', b'content')
        self.env['ir.attachment']._refresh_s3_stats()
        self.assertTrue(self.icp.get_param('s3_filestore.stats_computed_at'))
        self.assertTrue(int(self.icp.get_param('s3_filestore.stats_total_count')) >= 1)

    def test_refresh_s3_stats_counts_a_half_migrated_row_as_pending_not_synced(self):
        bucket, _ = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'content'})
        self.assertTrue(attach.store_fname.startswith('s3://'))
        # Simulate a half-migrated row: pointer on S3 *and* payload still local.
        self.env.cr.execute(
            "UPDATE ir_attachment SET db_datas = %s WHERE id = %s", [b'content', attach.id])

        self.env['ir.attachment']._refresh_s3_stats()
        status = self.env['ir.attachment'].get_s3_sync_status()
        self.assertGreaterEqual(status['pending_count'], 1)

    def test_get_s3_sync_status_ignores_empty_rows_in_progress(self):
        self._patch_bucket()
        self.env['ir.attachment'].create({'name': 'empty', 'raw': b''})
        self.env['ir.attachment']._refresh_s3_stats()
        status = self.env['ir.attachment'].get_s3_sync_status()
        self.assertEqual(status['syncable_count'], status['total_count'] - status['empty_count'])

    def test_refresh_s3_stats_now_requires_group_system(self):
        user = self.env['res.users'].create({
            'name': 'nobody3', 'login': 'nobody_s3_test3', 'groups_id': [(6, 0, [])]})
        with self.assertRaises(AccessError):
            self.env['ir.attachment'].with_user(user).refresh_s3_stats_now()

    def test_refresh_stats_failure_does_not_abort_the_sync_cron(self):
        with patch.object(type(self.env['ir.attachment']), '_refresh_s3_stats',
                           side_effect=psycopg2.Error("boom")):
            result = self.env['ir.attachment']._refresh_s3_stats_safe()
        self.assertFalse(result)

    # -- CORS -----------------------------------------------------------------

    def test_ensure_s3_cors_creates_rule_when_none_exists(self):
        bucket, _ = self._patch_bucket()
        bucket.meta.client.get_bucket_cors.side_effect = ClientError(
            {'Error': {'Code': 'NoSuchCORSConfiguration'}}, 'GetBucketCors')
        self.icp.set_param('web.base.url', 'https://example.com')

        self.env['ir.attachment']._ensure_s3_cors()

        args, kwargs = bucket.meta.client.put_bucket_cors.call_args
        rule = kwargs['CORSConfiguration']['CORSRules'][0]
        self.assertIn('https://example.com', rule['AllowedOrigins'])
        self.assertIn('HEAD', rule['AllowedMethods'])

    def test_ensure_s3_cors_adds_missing_expose_headers_to_existing_rule(self):
        bucket, _ = self._patch_bucket()
        bucket.meta.client.get_bucket_cors.return_value = {
            'CORSRules': [{
                'AllowedMethods': ['GET', 'POST', 'PUT', 'DELETE'],
                'AllowedOrigins': ['https://example.com'],
                'AllowedHeaders': ['*'],
                'ExposeHeaders': ['ETag'],
            }],
        }
        with patch.object(type(self.env['ir.attachment']), '_get_s3_cors_origins', return_value=[]):
            self.env['ir.attachment']._ensure_s3_cors()

        args, kwargs = bucket.meta.client.put_bucket_cors.call_args
        rule = kwargs['CORSConfiguration']['CORSRules'][0]
        self.assertEqual(rule['AllowedOrigins'], ['https://example.com'])
        self.assertEqual(
            set(rule['ExposeHeaders']),
            {'ETag', 'Content-Length', 'Content-Range', 'Accept-Ranges', 'Content-Type'},
        )

    # -- HTTP redirect layer (models/ir_http.py) -------------------------

    def test_binary_ir_attachment_redirect_local_storage_falls_through(self):
        """A regression guard: local-storage attachments must never redirect."""
        self.icp.set_param('ir_attachment.location', 'file')
        attach = self.env['ir.attachment'].create({'name': 'a.txt', 'raw': b'local content'})
        status, content, filename, mimetype, filehash = (
            self.env['ir.http']._binary_ir_attachment_redirect_content(attach))
        self.assertIsNone(status)

    def test_binary_ir_attachment_redirect_public_attachment_uses_cdn(self):
        self._patch_bucket()
        attach = self._public_image()
        status, content, filename, mimetype, filehash = (
            self.env['ir.http']._binary_ir_attachment_redirect_content(attach))
        self.assertEqual(status, 302)
        self.assertTrue(content.startswith('https://cdn.example.com/'))
        self.assertFalse(_is_presigned_s3_url(content))

    def test_binary_ir_attachment_redirect_private_attachment_uses_presigned_url(self):
        bucket, _ = self._patch_bucket()
        attach = self.env['ir.attachment'].create({
            'name': 'private.txt', 'raw': b'private content', 'public': False})
        status, content, filename, mimetype, filehash = (
            self.env['ir.http']._binary_ir_attachment_redirect_content(attach))
        self.assertEqual(status, 302)
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_binary_ir_attachment_redirect_force_local_falls_through(self):
        self._patch_bucket()
        attach = self._public_image()
        status, content, filename, mimetype, filehash = (
            self.env['ir.http'].with_context(s3_filestore_force_local=True)
            ._binary_ir_attachment_redirect_content(attach.with_context(s3_filestore_force_local=True)))
        self.assertIsNone(status)

    def test_get_s3_redirect_url_asset_bundle_is_not_redirected(self):
        self._patch_bucket()
        attach = self.env['ir.attachment'].create({
            'name': 'web.assets_backend.min.css', 'raw': b'body{}',
            'mimetype': 'text/css', 'res_model': 'ir.ui.view', 'res_id': 0})
        self.assertIsNone(attach._get_s3_redirect_url())

    def test_get_s3_redirect_url_js_asset_bundle_is_not_redirected(self):
        self._patch_bucket()
        attach = self.env['ir.attachment'].create({
            'name': 'web.assets_backend.min.js', 'raw': b'console.log(1)',
            'mimetype': 'application/javascript', 'res_model': 'ir.ui.view', 'res_id': 0})
        self.assertIsNone(attach._get_s3_redirect_url())

    def test_get_s3_redirect_url_website_logo_uses_public_url_without_public_flag(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self.env['ir.attachment'].create({
            'name': 'logo.png', 'raw': self._png_bytes(), 'mimetype': 'image/png',
            'res_model': 'website', 'res_field': 'logo', 'res_id': 1, 'public': False})
        url = attach._get_s3_redirect_url()
        self.assertTrue(url.startswith('https://cdn.example.com/'))

    def test_get_s3_redirect_url_other_website_field_still_presigned(self):
        bucket, _ = self._patch_bucket()
        attach = self.env['ir.attachment'].create({
            'name': 'other.png', 'raw': self._png_bytes(), 'mimetype': 'image/png',
            'res_model': 'website', 'res_field': 'some_other_field', 'res_id': 1, 'public': False})
        attach._get_s3_redirect_url()
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_response_by_status_presigned_redirect_is_private_and_short_lived(self):
        bucket, _ = self._patch_bucket()
        attach = self.env['ir.attachment'].create({
            'name': 'private.txt', 'raw': b'private content', 'public': False})
        url = attach._get_s3_redirect_url()
        with self._mock_request():
            response = self.env['ir.http']._response_by_status(302, [], url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.cache_control.max_age, S3_PRESIGNED_MAX_AGE)
        self.assertTrue(response.cache_control.private)

    def test_response_by_status_public_redirect_is_public_and_configurable(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_max_age', '120')
        attach = self._public_image()
        url = attach._get_s3_redirect_url()
        with self._mock_request():
            response = self.env['ir.http']._response_by_status(302, [], url)
        self.assertEqual(response.cache_control.max_age, 120)
        self.assertTrue(response.cache_control.public)

    def test_content_image_forces_local_bytes_when_resize_requested(self):
        """A /web/image request with a width/height must not redirect: core
        cannot resize a URL, so it would serve the unresized original."""
        self._patch_bucket()
        attach = self._public_image()
        with self._mock_request():
            status, headers, content = self.env['ir.http'].binary_content(
                model='ir.attachment', id=attach.id, field='datas')
            self.assertEqual(status, 302)

            response = self.env['ir.http']._content_image(
                model='ir.attachment', res_id=attach.id, field='datas', width=200, height=200)
        image = Image.open(io.BytesIO(response.data))
        self.assertEqual(image.size, (200, 150))

    def test_content_image_without_size_redirects(self):
        bucket, _ = self._patch_bucket()
        attach = self._public_image()
        with self._mock_request():
            response = self.env['ir.http']._content_image(
                model='ir.attachment', res_id=attach.id, field='datas')
        self.assertEqual(response.status_code, 302)
        bucket.meta.client.generate_presigned_url.assert_not_called()

    # -- ir.qweb.field.image (editor CDN round-trip integrity) ------------

    def test_load_remote_url_resolves_cdn_url_instead_of_downloading(self):
        self._patch_bucket()
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='logo.svg')

        with patch('odoo.addons.web_editor.models.ir_qweb.requests.get') as remote_get:
            value = self.env['ir.qweb.field.image'].load_remote_url(self._cdn_url_for(attach))
            remote_get.assert_not_called()

        self.assertEqual(base64.b64decode(value), SVG_BYTES)

    def test_load_remote_url_still_downloads_an_unrelated_url(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        with patch.object(
            type(self.env['ir.qweb.field.image']).__mro__[1], 'load_remote_url',
            return_value=b'delegated',
        ) as parent:
            value = self.env['ir.qweb.field.image'].load_remote_url(
                'https://images.example.org/cat.png')
        parent.assert_called_once()
        self.assertEqual(value, b'delegated')

    def test_from_html_refuses_to_persist_the_placeholder(self):
        element = lxml_html.fromstring(
            '<div><img src="/web/static/img/placeholder.png"/></div>')
        View = self.env['ir.ui.view']
        value = self.env['ir.qweb.field.image'].from_html(
            View, View._fields['arch_db'], element)
        self.assertIsNone(value)

    def test_find_by_s3_public_url_resolves_a_cdn_url(self):
        self._patch_bucket()
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='logo.svg')
        found = self.env['ir.attachment']._find_by_s3_public_url(self._cdn_url_for(attach))
        self.assertEqual(found, attach)

    def test_find_by_s3_public_url_ignores_foreign_and_malformed_urls(self):
        self._patch_bucket()
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='logo.svg')
        key = attach.store_fname[len('s3://'):]
        Attachment = self.env['ir.attachment']
        self.assertFalse(Attachment._find_by_s3_public_url('https://evil.example.com/' + key))
        self.assertFalse(Attachment._find_by_s3_public_url('https://cdn.example.com/etc/passwd'))
        self.assertFalse(Attachment._find_by_s3_public_url(''))

    def test_public_url_without_a_scheme_is_normalized(self):
        """A bare hostname is what admins type, and it breaks both consumers.

        _get_s3_public_url() would build a relative URL that resolves against
        the Odoo host instead of the CDN, and _find_by_s3_public_url() -- which
        matches on (scheme, netloc) -- could never fire, silently disabling the
        editor's placeholder-corruption guard.
        """
        self._patch_bucket()
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='logo.svg')
        key = attach.store_fname[len('s3://'):]
        self.icp.set_param('s3_filestore.public_url', 'cdn.example.com')
        Attachment = self.env['ir.attachment']
        self.assertEqual(
            Attachment._get_s3_public_url(key), 'https://cdn.example.com/' + key)
        self.assertEqual(
            Attachment._find_by_s3_public_url('https://cdn.example.com/' + key), attach)

    # -- misc fields/actions ------------------------------------------------

    def test_s3_filestore_url_false_for_local_attachment(self):
        self.icp.set_param('ir_attachment.location', 'file')
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'x'})
        self.assertFalse(attach.s3_filestore_url)

    def test_s3_filestore_url_uses_presigned_url_by_default(self):
        bucket, _ = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'x', 'public': False})
        self.assertTrue(attach.s3_filestore_url)
        bucket.meta.client.generate_presigned_url.assert_called()

    def test_s3_filestore_url_prefers_public_url_when_public(self):
        self._patch_bucket()
        attach = self._public_image()
        self.assertTrue(attach.s3_filestore_url.startswith('https://cdn.example.com/'))

    def test_action_open_s3_url_returns_act_url(self):
        self._patch_bucket()
        attach = self._public_image()
        action = attach.action_open_s3_url()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertEqual(action['url'], attach.s3_filestore_url)

    def test_action_open_s3_url_raises_for_local_attachment(self):
        self.icp.set_param('ir_attachment.location', 'file')
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'x'})
        with self.assertRaises(UserError):
            attach.action_open_s3_url()

    def test_s3_synced_true_for_s3_attachment(self):
        self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'x'})
        self.assertTrue(attach.s3_synced)

    def test_s3_synced_false_for_local_attachment(self):
        self.icp.set_param('ir_attachment.location', 'file')
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'x'})
        self.assertFalse(attach.s3_synced)

    def test_s3_synced_flips_when_attachment_moves_off_s3(self):
        self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'a', 'raw': b'x'})
        self.assertTrue(attach.s3_synced)
        self.icp.set_param('ir_attachment.location', 'file')
        attach.write({'raw': b'x', 'mimetype': attach.mimetype})
        self.assertFalse(attach.s3_synced)

    def test_get_storage_domain_s3_does_not_crash_force_storage(self):
        """force_storage() must not KeyError on the 's3' branch."""
        domain = self.env['ir.attachment']._get_storage_domain()
        self.assertIsInstance(domain, list)
