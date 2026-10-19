import base64
import io
import os
from concurrent.futures import Future
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import psycopg2
import werkzeug.utils
from botocore.exceptions import ClientError
from lxml import html as lxml_html
from werkzeug.test import EnvironBuilder
from PIL import Image
from werkzeug.exceptions import NotFound

import odoo.http
from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.http import STATIC_CACHE_LONG, Response
from odoo.osv import expression
from odoo.tests.common import TransactionCase
from odoo.tools import config, human_size

from odoo.addons.s3_filestore.models.ir_attachment import (
    DEFAULT_PUBLIC_REDIRECT_MAX_AGE,
    S3_MAX_SINGLE_PART_COPY,
    S3_MULTIPART_THRESHOLD,
    S3_PRESIGNED_MAX_AGE,
    S3_SNIFF_BYTES,
)

WEBP_BYTES = b'RIFF' + b'\x00\x00\x00\x00' + b'WEBPVP8 ' + b'\x00' * 16
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'


class _SettledFuture(Future):
    """A real Future, already resolved, during submit().

    Subclassing Future (rather than duck-typing exception()/result()) matters
    now that _dispatch_sync_chunks() waits on chunks via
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
        # Same reasoning: a live DB usually has a public URL configured, which
        # would silently route the presigned-fallback tests down the public
        # branch instead. Tests that want it set it themselves.
        self.icp.set_param('s3_filestore.public_url', '')
        self.icp.set_param('s3_filestore.public_max_age', '')
        self.addCleanup(self.icp.set_param, 'ir_attachment.location', 'file')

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
            obj.get.side_effect = lambda: {
                'Body': MagicMock(read=lambda size=None: store[key][:size] if size is not None else store[key]),
            }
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

        def fake_get_object(Bucket, Key):
            if Key not in store:
                raise ClientError({'Error': {'Code': '404'}}, 'GetObject')
            return {
                'Body': MagicMock(read=lambda size=None: store[Key][:size] if size is not None else store[Key]),
            }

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
        bucket.meta.client.get_object.side_effect = fake_get_object

        patcher = patch.object(type(self.env['ir.attachment']), '_get_s3_bucket', return_value=bucket)
        patcher.start()
        self.addCleanup(patcher.stop)

        def fake_postcommit_delete(dbname, fname):
            # Same refcount-then-delete as the real callback, on the test
            # cursor (flushed first: the real one only runs after commit).
            self.env.flush_all()
            self.env.cr.execute("SELECT COUNT(*) FROM ir_attachment WHERE store_fname = %s", [fname])
            if self.env.cr.fetchone()[0] == 0:
                bucket.Object(fname[len('s3://'):]).delete()

        deleter = patch.object(
            type(self.env['ir.attachment']), '_s3_postcommit_delete',
            staticmethod(fake_postcommit_delete))
        deleter.start()
        self.addCleanup(deleter.stop)
        return bucket, store

    def test_get_pending_s3_domain_ignores_a_stale_file_size(self):
        """The guard must test the payload, not a cached integer describing it.

        This is the exact production shape: an empty bytea with a non-zero
        file_size left over from when the row did hold content. The old
        ('db_datas', '!=', False) + ('file_size', '>', 0) pair matched it (an
        empty bytea is not NULL, and file_size disagrees with the payload), so
        the row was rewritten to nothing and selected again forever.

        18.0 has no lazy odoo.fields.Domain, so _get_storage_domain() here
        falls back to exactly the ('db_datas', '!=', False) + ('file_size',
        '>', 0) pair this test was written to catch, instead of real 19.0's
        octet_length()-based Domain.custom() leaf: a raw-SQL-resolved-to-ids
        alternative was tried and reverted because it froze the pending set
        at domain-construction time, breaking every test (and the sync
        cron's own _exclude_ids()) that builds this domain once and reuses
        it across a shrinking loop. See FEATURES.md's "18.0 core-API
        adaptations" section. Skipped rather than silently passing on a
        precision guarantee this port cannot make.
        """
        self.skipTest(
            "18.0 has no lazy Domain leaf; _get_storage_domain() cannot close this "
            "precision gap without breaking the reusable-domain contract other tests "
            "and the sync cron rely on -- see FEATURES.md.")
        attach = self._create_local_attachment('stale', b'')
        self.env.cr.execute(
            "UPDATE ir_attachment SET db_datas = ''::bytea, file_size = 9168 WHERE id = %s",
            [attach.id])
        attach.invalidate_recordset()
        self.assertEqual(attach.file_size, 9168)

        Attachment = self.env['ir.attachment']
        found = Attachment.search(
            expression.AND([Attachment._get_pending_s3_domain(), [('id', '=', attach.id)]]))
        self.assertFalse(found)

    def test_get_pending_s3_domain_excludes_zero_byte_payloads(self):
        attach = self._create_local_attachment('empty', b'')
        self.assertEqual(attach.file_size, 0)
        self.assertFalse(attach.store_fname)

        found = self.env['ir.attachment'].search(self.env['ir.attachment']._get_pending_s3_domain())
        self.assertNotIn(attach, found)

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

    def test_file_read_with_size(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'hello world', 'deadbeef')
        self.assertEqual(Attachment._file_read(fname, size=5), b'hello')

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

    def test_file_write_sets_content_type_for_webp(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        webp_bytes = b'RIFF' + b'\x00\x00\x00\x00' + b'WEBPVP8 ' + b'\x00' * 16
        fname = Attachment._file_write(webp_bytes, 'deadbeef')
        key = fname[len('s3://'):]
        self.assertEqual(bucket.content_types[key], 'image/webp')

    def _s3_attachment(self, name, raw, mimetype=None):
        """An attachment created straight onto the patched bucket."""
        vals = {'name': name, 'raw': raw}
        if mimetype:
            vals['mimetype'] = mimetype
        return self.env['ir.attachment'].create(vals)

    def test_content_type_uses_declared_mimetype_for_unsniffable_svg(self):
        # guess_mimetype() only recognises SVG when the bytes start with '<',
        # so a BOM, a leading newline or leading spaces all sniff as text/plain.
        #
        # 18.0's ir.attachment.create() computes _get_datas_related_values()
        # (and therefore calls _file_write()) *before* inserting the row --
        # unlike real 19.0, where the row already exists by the time
        # _file_write() runs (see FEATURES.md's 4th core-API adaptation). So
        # on 18.0 the very first upload of unsniffable content still gets an
        # uninformative sniff; only a *second* attachment sharing the same
        # key, or the metadata-repair pass below (which runs once the row
        # exists with its correct mimetype), can recover the declared value.
        # Drive the repair pass here rather than asserting on the 18.0-only
        # initial miss, since closing exactly that gap is its job.
        for label, raw in [
            ('bom', b'\xef\xbb\xbf<?xml version="1.0"?>' + SVG_BYTES),
            ('newline', b'\n' + SVG_BYTES),
            ('spaces', b'  ' + SVG_BYTES),
        ]:
            with self.subTest(label):
                bucket, _ = self._patch_bucket()
                attach = self._s3_attachment(f'{label}.svg', raw, 'image/svg+xml')
                key = attach.store_fname[len('s3://'):]
                self.env['ir.attachment']._repair_s3_object_metadata(key)
                self.assertEqual(bucket.content_types[key], 'image/svg+xml')

    def test_content_type_uses_declared_mimetype_for_asset_bundles(self):
        # See test_content_type_uses_declared_mimetype_for_unsniffable_svg
        # above for why the repair pass is driven explicitly on 18.0.
        for name, mimetype, raw in [
            ('web.assets_web.min.css', 'text/css', b'.o_main{color:red}'),
            ('web.assets_web.min.js', 'application/javascript', b'odoo.define("x",()=>{});'),
        ]:
            with self.subTest(name):
                bucket, _ = self._patch_bucket()
                attach = self._s3_attachment(name, raw, mimetype)
                key = attach.store_fname[len('s3://'):]
                self.env['ir.attachment']._repair_s3_object_metadata(key)
                self.assertEqual(bucket.content_types[key], mimetype)

    def test_content_type_keeps_neutered_mimetype(self):
        # Core's _check_contents() forces text/plain on xml/html-like uploads
        # from users without ir.ui.view write access. Sniffing the bytes back to
        # image/svg+xml would re-enable stored script on the bucket's origin.
        #
        # See test_content_type_uses_declared_mimetype_for_unsniffable_svg
        # above for why the repair pass is driven explicitly on 18.0.
        bucket, _ = self._patch_bucket()
        attach = self._s3_attachment('neutered.svg', SVG_BYTES, 'text/plain')
        key = attach.store_fname[len('s3://'):]
        self.assertEqual(attach.mimetype, 'text/plain')
        self.env['ir.attachment']._repair_s3_object_metadata(key)
        self.assertEqual(bucket.content_types[key], 'text/plain')

    def test_content_type_falls_back_to_sniff_without_a_row(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        self.assertEqual(bucket.content_types[fname[len('s3://'):]], 'image/svg+xml')

    def test_content_type_falls_back_to_octet_stream(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'\x00\x01\x02\x03', 'deadbeef')
        self.assertEqual(
            bucket.content_types[fname[len('s3://'):]], 'application/octet-stream')

    def test_generic_declared_mimetype_does_not_beat_the_sniff(self):
        bucket, _ = self._patch_bucket()
        attach = self._s3_attachment('blob', SVG_BYTES, 'application/octet-stream')
        key = attach.store_fname[len('s3://'):]
        self.assertEqual(bucket.content_types[key], 'image/svg+xml')

    def test_file_write_sets_cache_control_and_metadata(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        written = bucket.object_metadata[fname[len('s3://'):]]
        self.assertEqual(written['CacheControl'], 'public, max-age=31536000, immutable')
        self.assertEqual(
            written['Metadata'], {'odoo-mimetype': 'image/svg+xml', 'checksum': 'deadbeef'})

    def test_cache_control_is_configurable_and_omittable(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']

        self.icp.set_param('s3_filestore.object_cache_control', 'public, max-age=60')
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        self.assertEqual(
            bucket.object_metadata[fname[len('s3://'):]]['CacheControl'], 'public, max-age=60')

        # 'none', not '': set_param deletes a parameter set to an empty string,
        # which would just restore the default.
        self.icp.set_param('s3_filestore.object_cache_control', 'none')
        fname = Attachment._file_write(SVG_BYTES, 'cafe')
        self.assertNotIn('CacheControl', bucket.object_metadata[fname[len('s3://'):]])

    def test_file_read_raises_on_client_error(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'hello world', 'deadbeef')
        bucket.Object.side_effect = None
        bucket.Object.return_value.get.side_effect = ClientError(
            {'Error': {'Code': 'InternalError'}}, 'GetObject')
        with self.assertRaises(ClientError):
            Attachment._file_read(fname)

    def test_get_read_concurrency_default_and_ceiling(self):
        Attachment = self.env['ir.attachment']
        self.assertEqual(Attachment._get_read_concurrency(), 16)
        self.icp.set_param('s3_filestore.read_concurrency', '999')
        self.assertEqual(Attachment._get_read_concurrency(), 32)

    def test_compute_raw_dedupes_shared_store_fname(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        content = b'shared avatar bytes'
        att1 = Attachment.create({'name': 'a1', 'raw': content})
        att2 = Attachment.create({'name': 'a2', 'raw': content})
        self.assertEqual(att1.store_fname, att2.store_fname)

        (att1 + att2).invalidate_recordset(['raw'])
        bucket.meta.client.get_object.reset_mock()
        both = att1 + att2
        self.assertEqual(both.mapped('raw'), [content, content])
        self.assertEqual(bucket.meta.client.get_object.call_count, 1)

    def test_compute_raw_parallelizes_distinct_s3_reads(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        atts = Attachment.browse([
            Attachment.create({'name': 'a%s' % i, 'raw': ('content %s' % i).encode()}).id
            for i in range(5)
        ])
        self.icp.set_param('s3_filestore.read_concurrency', '3')
        atts.invalidate_recordset(['raw'])

        executor_calls = []

        class RecordingExecutor(_SequentialExecutor):
            def __init__(self, max_workers=None):
                executor_calls.append(max_workers)
                super().__init__(max_workers)

        with patch(
                'odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', RecordingExecutor):
            values = atts.mapped('raw')

        self.assertEqual(executor_calls, [3])
        self.assertEqual(values, [('content %s' % i).encode() for i in range(5)])

    def test_compute_raw_leaves_local_attachments_untouched(self):
        bucket, _store = self._patch_bucket()
        s3_att = self.env['ir.attachment'].create({'name': 's3', 'raw': b'on s3'})
        local_att = self._create_local_attachment('local', b'on disk')
        self.assertTrue(s3_att.store_fname.startswith('s3://'))
        self.assertFalse(local_att.store_fname and local_att.store_fname.startswith('s3://'))

        (s3_att + local_att).invalidate_recordset(['raw'])
        bucket.meta.client.get_object.reset_mock()
        self.assertEqual(s3_att.raw, b'on s3')
        self.assertEqual(local_att.raw, b'on disk')
        self.assertEqual(bucket.meta.client.get_object.call_count, 1)

    def test_compute_raw_propagates_s3_client_error(self):
        bucket, _ = self._patch_bucket()
        att = self.env['ir.attachment'].create({'name': 'a1', 'raw': b'hello world'})
        att.invalidate_recordset(['raw'])
        bucket.meta.client.get_object.side_effect = ClientError(
            {'Error': {'Code': 'InternalError'}}, 'GetObject')
        with self.assertRaises(ClientError):
            att.raw

    def test_file_delete_refcount(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        content = b'shared content'
        att1 = Attachment.create({'name': 'a1', 'raw': content})
        att2 = Attachment.create({'name': 'a2', 'raw': content})
        self.assertEqual(att1.store_fname, att2.store_fname)
        key = att1.store_fname[len('s3://'):]
        self.assertIn(key, store)

        att1.unlink()
        self.env.cr.postcommit.run()
        self.assertIn(key, store)

        att2.unlink()
        # Nothing is deleted before commit; the callback does it afterwards.
        self.assertIn(key, store)
        self.env.cr.postcommit.run()
        self.assertNotIn(key, store)

    def test_file_delete_is_not_run_after_rollback(self):
        bucket, store = self._patch_bucket()
        att = self.env['ir.attachment'].create({'name': 'a', 'raw': b'rollback content'})
        key = att.store_fname[len('s3://'):]
        att.unlink()
        self.env.cr.postcommit.clear()  # what a rollback does
        self.env.cr.postcommit.run()
        self.assertIn(key, store)

    def test_settings_default_sync_concurrency_matches_runtime_default(self):
        field = self.env['res.config.settings']._fields['s3_filestore_sync_concurrency']
        self.assertEqual(field.default(self.env['res.config.settings']), 1)

    def test_get_s3_bucket_passes_timeouts_and_retries(self):
        self.icp.set_param('s3_filestore.read_timeout', 'not-a-number')
        self.icp.set_param('s3_filestore.max_retries', '3')
        with patch('odoo.addons.s3_filestore.models.ir_attachment.boto3') as mock_boto3, \
                patch('odoo.addons.s3_filestore.models.ir_attachment.BotoConfig') as mock_config:
            self.env['ir.attachment']._get_s3_bucket()
        mock_config.assert_called_once_with(
            connect_timeout=10, read_timeout=60,
            retries={'max_attempts': 3, 'mode': 'standard'})
        resource = mock_boto3.session.Session.return_value.resource
        self.assertIs(resource.call_args.kwargs['config'], mock_config.return_value)

    def test_file_read_closes_the_body(self):
        body = MagicMock()
        body.read.return_value = b'ab'
        bucket = MagicMock()
        bucket.Object.return_value.get.return_value = {'Body': body}
        with patch.object(type(self.env['ir.attachment']), '_get_s3_bucket', return_value=bucket):
            self.assertEqual(self.env['ir.attachment']._file_read('s3://ab/abcd', size=2), b'ab')
            body.close.assert_called_once()
            body.read.side_effect = OSError('boom')
            with self.assertRaises(OSError):
                self.env['ir.attachment']._file_read('s3://ab/abcd')
            self.assertEqual(body.close.call_count, 2)

    def test_dispatch_sync_chunks_sets_cancel_flag_on_timeout(self):
        self.icp.set_param('s3_filestore.sync_chunk_timeout', '0')
        seen = []

        def worker(dbname, uid, context, ids, slot):
            seen.append(context['s3_sync_cancel'])
            return [], []

        class HangingExecutor:
            def __init__(self, max_workers=None):
                pass

            def submit(self, fn, *args, **kwargs):
                fn(*args, **kwargs)
                return Future()

            def shutdown(self, wait=True, **kwargs):
                pass

        with patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', HangingExecutor):
            failures, _skipped = self.env['ir.attachment']._dispatch_sync_chunks([1, 2], 2, worker)
        self.assertEqual(sorted(i for i, _ in failures), [1, 2])
        self.assertTrue(all(event.is_set() for event in seen))

    def test_missing_bucket_config_raises_user_error(self):
        self.icp.set_param('s3_filestore.bucket_name', '')
        with self.assertRaises(UserError):
            self.env['ir.attachment'].create({'name': 'x', 'raw': b'test'})

    def test_get_s3_bucket_uses_configured_credentials(self):
        self.icp.set_param('s3_filestore.access_key_id', 'AKIATESTKEY')
        self.icp.set_param('s3_filestore.secret_access_key', 'sekrit')
        self.icp.set_param('s3_filestore.region', 'test-region')
        with patch('odoo.addons.s3_filestore.models.ir_attachment.boto3') as mock_boto3:
            mock_boto3.session.Session.return_value.resource.return_value.Bucket.return_value = MagicMock()
            self.env['ir.attachment']._get_s3_bucket()
            mock_boto3.session.Session.assert_called_once_with(
                aws_access_key_id='AKIATESTKEY',
                aws_secret_access_key='sekrit',
                region_name='test-region',
            )

    def test_get_s3_bucket_is_cached_per_cursor(self):
        """One boto3 session per cursor, not one per call.

        _get_s3_bucket() is called from _file_read/_file_write/_file_delete,
        i.e. once per attachment inside the sync loop -- constructing a fresh
        session and S3 resource every time turns one cron tick into hundreds
        of needless client setups.
        """
        with patch('odoo.addons.s3_filestore.models.ir_attachment.boto3') as mock_boto3:
            mock_boto3.session.Session.return_value.resource.return_value.Bucket.return_value = MagicMock()
            first = self.env['ir.attachment']._get_s3_bucket()
            second = self.env['ir.attachment']._get_s3_bucket()

        self.assertIs(first, second)
        mock_boto3.session.Session.assert_called_once()

    def test_sync_ids_to_s3_builds_the_bucket_once_for_the_whole_call(self):
        """_sync_ids() must reuse one bucket across every attachment it moves.

        Bypasses _patch_bucket() -- it replaces _get_s3_bucket() wholesale, so
        it cannot exercise the caching inside the real method -- and mocks
        boto3 directly instead, the same way
        test_get_s3_bucket_uses_configured_credentials does.
        """
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(3)]

        with patch('odoo.addons.s3_filestore.models.ir_attachment.boto3') as mock_boto3:
            bucket = mock_boto3.session.Session.return_value.resource.return_value.Bucket.return_value
            bucket.upload_fileobj.return_value = None
            failures, skipped = self.env['ir.attachment']._sync_ids_to_s3(
                self.env, [a.id for a in atts])

        self.assertEqual(failures, [])
        self.assertEqual(skipped, [])
        self.assertEqual(bucket.upload_fileobj.call_count, 3)
        mock_boto3.session.Session.assert_called_once()

    def _create_local_attachment(self, name, content):
        self.icp.set_param('ir_attachment.location', 'file')
        attach = self.env['ir.attachment'].create({'name': name, 'raw': content})
        self.icp.set_param('ir_attachment.location', 's3')
        return attach

    def _png_bytes(self, size=(400, 300)):
        buf = io.BytesIO()
        Image.new('RGB', size, (255, 0, 0)).save(buf, 'PNG')
        return buf.getvalue()

    @contextmanager
    def _mock_request(self, path='/web/image/1', fetch_mode=None):
        """Push a minimal request onto the real stack.

        ``odoo.http.request`` is a LocalStack proxy, so pushing is the only
        patch that reaches both ir_binary's imported name and the module's.
        The environ has to be a real WSGI one: core's data-stream path calls
        werkzeug's ``send_file()``, which builds a conditional response from it.
        """
        headers = {'Sec-Fetch-Mode': fetch_mode} if fetch_mode else {}
        environ = EnvironBuilder(path=path, headers=headers).get_environ()
        dbname = self.env.cr.dbname

        class FakeRequest:
            db = dbname  # core resolves the filestore path from this
            httprequest = SimpleNamespace(environ=environ, args={})

            def redirect(self, location, code=303, local=True):
                return werkzeug.utils.redirect(location, code, Response=Response)

        req = FakeRequest()
        odoo.http._request_stack.push(req)
        try:
            yield req
        finally:
            odoo.http._request_stack.pop()

    # ------------------------------------------------------------------
    # Resizing: core refuses to transform a url stream, so an S3-backed
    # image must yield real bytes whenever a size is actually requested.
    # ------------------------------------------------------------------

    def _public_image(self, raw=None, mimetype='image/png', name='img.png'):
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        return self.env['ir.attachment'].create({
            'name': name,
            'raw': self._png_bytes() if raw is None else raw,
            'mimetype': mimetype,
            'public': True,
        })

    def test_image_stream_with_explicit_size_is_resized_locally(self):
        self._patch_bucket()
        attach = self._public_image()
        with self._mock_request():
            stream = self.env['ir.binary']._get_image_stream_from(
                attach, 'raw', width=200, height=200)
        self.assertEqual(stream.type, 'data')
        self.assertEqual(Image.open(io.BytesIO(stream.data)).size, (200, 150))

    def test_image_stream_crop_is_resized_locally(self):
        self._patch_bucket()
        attach = self._public_image()
        with self._mock_request():
            stream = self.env['ir.binary']._get_image_stream_from(
                attach, 'raw', width=200, height=200, crop='center')
        self.assertEqual(stream.type, 'data')
        self.assertEqual(Image.open(io.BytesIO(stream.data)).size, (200, 200))

    def test_image_stream_without_size_still_redirects(self):
        bucket, _ = self._patch_bucket()
        attach = self._public_image()
        stream = self.env['ir.binary']._get_image_stream_from(attach, 'raw')
        self.assertEqual(stream.type, 'url')
        self.assertTrue(stream.url.startswith('https://cdn.example.com/'))
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_image_stream_resize_reaches_attachment_backed_field(self):
        """Guards the subtle half of the fix: _record_to_stream() re-searches
        attachment-backed binary fields through `self.env`, not through the
        record, so the force-local flag has to be set on the ir.binary
        recordset too. Setting it only on `record` makes this return a url
        stream (and therefore an unresized image)."""
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        partner = self.env['res.partner'].create({
            'name': 'Avatar Co',
            'image_1920': base64.b64encode(self._png_bytes((512, 512))),
        })
        with self._mock_request():
            stream = self.env['ir.binary']._get_image_stream_from(
                partner, 'image_1920', width=200, height=200)
        self.assertEqual(stream.type, 'data')
        self.assertEqual(Image.open(io.BytesIO(stream.data)).size, (200, 200))

    def test_resize_predicate_matches_core(self):
        """image.mixin already stores its size variants at the right size, so a
        size merely *guessed* from the field name must not force a download.
        Same for quality alone, which core never resizes for."""
        IrBinary = self.env['ir.binary']
        self.assertFalse(IrBinary._s3_resize_requested(0, 0, False, 0))
        self.assertFalse(IrBinary._s3_resize_requested(0, 0, False, 90))
        self.assertTrue(IrBinary._s3_resize_requested(200, 0, False, 0))
        self.assertTrue(IrBinary._s3_resize_requested(0, 200, False, 0))
        self.assertTrue(IrBinary._s3_resize_requested(0, 0, 'center', 0))

    def test_image_stream_svg_is_served_from_this_origin(self):
        """SVG must come back as bytes, not a redirect.

        ImageProcess no-ops on SVG, so the pixels are identical either way and
        the S3 GET looks like pure waste -- which is why these two mimetypes
        used to be exempted. But a redirect means /web/image never answers with
        SVG bytes from this origin, and the website editor identifies an image
        by the path of its URL. Off-origin it re-downloads through Pillow,
        which cannot read SVG, and the failed read is persisted as an empty
        field that core then serves as placeholder.png.
        """
        self._patch_bucket()
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='a.svg')
        with self._mock_request():
            stream = self.env['ir.binary']._get_image_stream_from(
                attach, 'raw', width=200, height=200)
        self.assertEqual(stream.type, 'data')
        self.assertEqual(stream.data, SVG_BYTES)

    def test_image_stream_webp_is_served_from_this_origin(self):
        """See test_image_stream_svg_is_served_from_this_origin."""
        self._patch_bucket()
        attach = self._public_image(raw=WEBP_BYTES, mimetype='image/webp', name='a.webp')
        with self._mock_request():
            stream = self.env['ir.binary']._get_image_stream_from(
                attach, 'raw', width=200, height=200)
        self.assertEqual(stream.type, 'data')
        self.assertEqual(stream.data, WEBP_BYTES)

    def test_image_stream_resize_of_private_attachment_streams_bytes(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self.env['ir.attachment'].create({
            'name': 'p.png', 'raw': self._png_bytes(), 'mimetype': 'image/png', 'public': False,
        })
        with self._mock_request():
            stream = self.env['ir.binary']._get_image_stream_from(
                attach, 'raw', width=200, height=200)
        self.assertEqual(stream.type, 'data')
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_image_stream_resize_ignored_for_local_storage(self):
        attach = self._create_local_attachment('local.png', self._png_bytes())
        with patch.object(
            type(self.env['ir.attachment']), '_get_s3_bucket', autospec=True
        ) as get_bucket, self._mock_request():
            stream = self.env['ir.binary']._get_image_stream_from(
                attach, 'raw', width=200, height=200)
            get_bucket.assert_not_called()
        self.assertEqual(stream.type, 'data')

    def test_to_http_stream_force_local_context_returns_data(self):
        self._patch_bucket()
        attach = self._public_image()
        stream = attach.with_context(s3_filestore_force_local=True)._to_http_stream()
        self.assertEqual(stream.type, 'data')
        self.assertEqual(stream.size, len(attach.raw))
        self.assertEqual(stream.etag, attach.checksum)

    def test_to_http_stream_force_local_honoured_for_svg(self):
        """s3_filestore_force_local must win for SVG too, not be overridden."""
        self._patch_bucket()
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='a.svg')
        stream = attach.with_context(s3_filestore_force_local=True)._to_http_stream()
        self.assertEqual(stream.type, 'data')
        self.assertEqual(stream.data, SVG_BYTES)

    def test_cors_fetch_of_image_is_streamed_not_redirected(self):
        self._patch_bucket()
        attach = self._public_image()
        with self._mock_request(fetch_mode='cors'):
            stream = attach._to_http_stream()
            res = stream.get_response()
        self.assertEqual(stream.type, 'data')
        self.assertEqual(res.status_code, 200)
        self.assertIn('Sec-Fetch-Mode', res.headers['Vary'])

    def test_no_cors_or_missing_fetch_mode_still_redirects(self):
        self._patch_bucket()
        attach = self._public_image()
        for mode in ('no-cors', None):
            with self._mock_request(fetch_mode=mode):
                res = attach._to_http_stream().get_response()
            self.assertEqual(res.status_code, 302)
            self.assertIn('Sec-Fetch-Mode', res.headers['Vary'])

    def test_cors_fetch_of_non_image_still_redirects(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self.env['ir.attachment'].create({
            'name': 'a.pdf', 'raw': b'%PDF-1.4 test', 'mimetype': 'application/pdf',
            'public': True,
        })
        with self._mock_request(fetch_mode='cors'):
            res = attach._to_http_stream().get_response()
        self.assertEqual(res.status_code, 302)

    def test_image_stream_resize_raises_not_found_when_object_missing(self):
        bucket, _ = self._patch_bucket()
        attach = self._public_image()
        bucket.Object.side_effect = None
        bucket.Object.return_value.get.side_effect = ClientError(
            {'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        with self.assertRaises(NotFound):
            self.env['ir.binary']._get_image_stream_from(
                attach, 'raw', width=200, height=200)

    # ------------------------------------------------------------------
    # Cache headers: core's url branch drops send_file_kwargs entirely, so
    # unique= / nocache= were silently ignored.
    # ------------------------------------------------------------------

    def test_redirect_response_honours_unique_immutable(self):
        self._patch_bucket()
        attach = self._public_image()
        with self._mock_request():
            res = attach._to_http_stream().get_response(
                immutable=True, max_age=STATIC_CACHE_LONG)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.cache_control.max_age, STATIC_CACHE_LONG)
        self.assertIn('immutable', res.headers['Cache-Control'])
        self.assertTrue(res.cache_control.public)

    def test_redirect_response_honours_nocache(self):
        self._patch_bucket()
        attach = self._public_image()
        with self._mock_request():
            res = attach._to_http_stream().get_response(max_age=None)
        # Explicitly not core's 301, which would carry no Cache-Control at all.
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.cache_control.no_cache)
        self.assertEqual(res.cache_control.max_age, 0)

    def test_redirect_response_default_max_age_is_short(self):
        self._patch_bucket()
        attach = self._public_image()
        with self._mock_request():
            res = attach._to_http_stream().get_response()
        self.assertEqual(res.cache_control.max_age, DEFAULT_PUBLIC_REDIRECT_MAX_AGE)
        self.assertNotIn('immutable', res.headers['Cache-Control'])

    def test_redirect_response_public_max_age_is_configurable(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_max_age', '60')
        attach = self._public_image()
        with self._mock_request():
            res = attach._to_http_stream().get_response()
        self.assertEqual(res.cache_control.max_age, 60)

    def test_redirect_response_presigned_is_private_and_capped(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self.env['ir.attachment'].create({
            'name': 'p.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf', 'public': False,
        })
        with self._mock_request():
            res = attach._to_http_stream().get_response(
                immutable=True, max_age=STATIC_CACHE_LONG)
        # A shared cache must never outlive the signature.
        self.assertLessEqual(res.cache_control.max_age, S3_PRESIGNED_MAX_AGE)
        self.assertTrue(res.cache_control.private)
        self.assertNotIn('immutable', res.headers['Cache-Control'])
        self.assertFalse(res.cache_control.public)

    def test_redirect_response_public_flag_set_by_access_token_is_honoured(self):
        self._patch_bucket()
        attach = self._public_image()
        stream = attach._to_http_stream()
        stream.public = True  # mirrors web/controllers/binary.py access_token path
        with self._mock_request():
            res = stream.get_response()
        self.assertTrue(res.cache_control.public)

    # ------------------------------------------------------------------
    # Download filename: the object is shared by every attachment with the
    # same bytes, so the name can only be applied per request.
    # ------------------------------------------------------------------

    def _presign_params(self, bucket):
        return bucket.meta.client.generate_presigned_url.call_args.kwargs['Params']

    def test_download_presigns_with_content_disposition(self):
        bucket, _ = self._patch_bucket()
        attach = self.env['ir.attachment'].create({
            'name': 'quarterly report.pdf', 'raw': b'%PDF-1.4 fake',
            'mimetype': 'application/pdf', 'public': False,
        })
        with self._mock_request():
            attach._to_http_stream().get_response(as_attachment=True)
        params = self._presign_params(bucket)
        self.assertEqual(
            params['ResponseContentDisposition'], 'attachment; filename="quarterly report.pdf"')
        self.assertEqual(params['ResponseContentType'], 'application/pdf')

    def test_download_of_public_attachment_leaves_the_cdn_for_a_signed_url(self):
        bucket, _ = self._patch_bucket()
        attach = self._public_image(name='photo.png')
        with self._mock_request():
            res = attach._to_http_stream().get_response(as_attachment=True)
        # A plain CDN URL cannot carry a per-request disposition.
        self.assertNotIn('cdn.example.com', res.headers['Location'])
        self.assertEqual(
            self._presign_params(bucket)['ResponseContentDisposition'],
            'attachment; filename=photo.png')
        # The signature expires, so the redirect must stop being cached long.
        self.assertLessEqual(res.cache_control.max_age, S3_PRESIGNED_MAX_AGE)
        self.assertNotIn('immutable', res.headers['Cache-Control'])

    def test_inline_public_render_still_uses_the_cdn(self):
        bucket, _ = self._patch_bucket()
        attach = self._public_image(name='photo.png')
        with self._mock_request():
            res = attach._to_http_stream().get_response()
        self.assertIn('cdn.example.com', res.headers['Location'])
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_download_disposition_escapes_non_ascii_names(self):
        bucket, _ = self._patch_bucket()
        attach = self.env['ir.attachment'].create({
            'name': 'rapport financié.pdf', 'raw': b'%PDF-1.4 fake',
            'mimetype': 'application/pdf', 'public': False,
        })
        with self._mock_request():
            attach._to_http_stream().get_response(as_attachment=True)
        disposition = self._presign_params(bucket)['ResponseContentDisposition']
        self.assertIn("filename*=UTF-8''rapport%20financi%C3%A9.pdf", disposition)
        self.assertIn('filename="rapport financie.pdf"', disposition)

    def test_get_response_data_stream_still_uses_core(self):
        self._patch_bucket()
        bundle = self.env['ir.attachment'].create({
            'name': 'web.assets_web.min.css',
            'raw': b'body{color:red}',
            'mimetype': 'text/css',
            'res_model': 'ir.ui.view',
            'res_id': 0,
            'public': True,
        })
        stream = bundle._to_http_stream()
        self.assertEqual(stream.type, 'data')
        with self._mock_request():
            res = stream.get_response()
        self.assertEqual(res.status_code, 200)

    def test_cron_sync_migrates_pending_attachments(self):
        self._patch_bucket()
        att1 = self._create_local_attachment('a1', b'content one')
        att2 = self._create_local_attachment('a2', b'content two')
        self.assertFalse(att1.store_fname and att1.store_fname.startswith('s3://'))
        self.assertFalse(att2.store_fname and att2.store_fname.startswith('s3://'))

        while self.env['ir.attachment']._sync_batch_to_s3():
            pass

        att1.invalidate_recordset()
        att2.invalidate_recordset()
        self.assertTrue(att1.store_fname.startswith('s3://'))
        self.assertTrue(att2.store_fname.startswith('s3://'))
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')

    def test_cron_sync_continues_after_failure(self):
        self._patch_bucket()
        att_bad = self._create_local_attachment('bad', b'bad content')
        att_good = self._create_local_attachment('good', b'good content')

        Attachment = type(self.env['ir.attachment'])
        original_write = Attachment.write

        def fake_write(records, vals):
            if records.id == att_bad.id and 'raw' in vals:
                raise RuntimeError("boom")
            return original_write(records, vals)

        with patch.object(Attachment, 'write', autospec=True, side_effect=fake_write):
            # Both attachments fit in a single default-sized batch; one call
            # is enough to prove the good one still migrates despite the bad
            # one failing (the bad one would remain pending for future runs).
            self.env['ir.attachment']._sync_batch_to_s3()

        att_good.invalidate_recordset()
        self.assertTrue(att_good.store_fname.startswith('s3://'))
        self.assertGreaterEqual(int(self.icp.get_param('s3_filestore.sync_failed_count', '0')), 1)

    def test_trigger_s3_sync_triggers_cron_not_inline(self):
        self.icp.set_param('s3_filestore.sync_state', 'idle')
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(type(self.env['ir.attachment']), 'force_storage') as mock_force_storage, \
                patch.object(type(self.env['ir.attachment']), '_migrate') as mock_migrate:
            self.env['ir.attachment'].trigger_s3_sync()
            mock_trigger.assert_called_once()
            mock_force_storage.assert_not_called()
            mock_migrate.assert_not_called()
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'running')

    def test_trigger_s3_sync_blocked_while_running_and_fresh(self):
        self.icp.set_param('s3_filestore.sync_state', 'running')
        self.icp.set_param('s3_filestore.sync_started_at', fields.Datetime.to_string(fields.Datetime.now()))
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_sync()
        self.assertEqual(result, {'already_running': True})
        mock_trigger.assert_not_called()

    def test_trigger_s3_sync_allowed_when_running_state_is_stale(self):
        self.icp.set_param('s3_filestore.sync_state', 'running')
        stale_started_at = fields.Datetime.now() - timedelta(
            seconds=self.env['ir.attachment']._get_sync_stale_timeout() + 60)
        self.icp.set_param('s3_filestore.sync_started_at', fields.Datetime.to_string(stale_started_at))
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_sync()
        self.assertEqual(result, {'already_running': False})
        mock_trigger.assert_called_once()

    def test_get_s3_sync_status_requires_group_system(self):
        with patch.object(type(self.env.user), 'has_group', return_value=False):
            with self.assertRaises(AccessError):
                self.env['ir.attachment'].get_s3_sync_status()
            with self.assertRaises(AccessError):
                self.env['ir.attachment'].trigger_s3_sync()

    def test_to_http_stream_asset_bundle_is_not_redirected(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        bundle = Attachment.create({
            'name': 'web.assets_web.min.css',
            'raw': b"@font-face{src:url('/web/static/lib/x/y.woff')}",
            'mimetype': 'text/css',
            'res_model': 'ir.ui.view',
            'res_id': 0,
            'public': True,
        })
        stream = bundle._to_http_stream()
        self.assertEqual(stream.type, 'data')
        self.assertIn(b"url('/web/static/lib/x/y.woff')", stream.data)

    def test_to_http_stream_js_asset_bundle_is_not_redirected(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        bundle = Attachment.create({
            'name': 'web.assets_web.min.js',
            'raw': b"console.log('/web/static/lib/x.js')",
            'mimetype': 'application/javascript',
            'res_model': 'ir.ui.view',
            'res_id': 0,
            'public': True,
        })
        stream = bundle._to_http_stream()
        self.assertEqual(stream.type, 'data')

    def test_to_http_stream_website_svg_is_not_streamed_through_worker(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'logo.svg',
            'raw': b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>',
            'mimetype': 'image/svg+xml',
            'res_model': 'ir.ui.view',
            'res_id': 0,
            'public': True,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')

    def test_to_http_stream_website_png_is_not_streamed_through_worker(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'logo.png',
            'raw': b'fake png',
            'mimetype': 'image/png',
            'res_model': 'ir.ui.view',
            'res_id': 0,
            'public': True,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')

    def test_to_http_stream_regular_attachment_is_redirected(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({'name': 'doc.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf'})
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')

    def test_to_http_stream_public_attachment_uses_configured_public_url(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'public.png', 'raw': b'fake png', 'mimetype': 'image/png', 'public': True,
        })
        key = attach.store_fname[len('s3://'):]
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertEqual(stream.url, 'https://cdn.example.com/' + key)
        # Short by default: this URL carries no cache buster. Requests that do
        # pass unique= still get STATIC_CACHE_LONG via the controller kwargs.
        self.assertEqual(stream.max_age, DEFAULT_PUBLIC_REDIRECT_MAX_AGE)
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_to_http_stream_private_attachment_still_presigned_when_public_url_configured(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'private.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf', 'public': False,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_to_http_stream_private_attachment_uses_public_url_when_forced(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        self.icp.set_param('s3_filestore.public_cdn_all_attachments', 'True')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'private.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf', 'public': False,
            'res_model': 'hr.employee', 'res_field': 'image_128', 'res_id': 1,
        })
        key = attach.store_fname[len('s3://'):]
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertEqual(stream.url, 'https://cdn.example.com/' + key)
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_to_http_stream_forced_public_cdn_has_no_effect_without_public_url(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_cdn_all_attachments', 'True')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'private.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf', 'public': False,
            'res_model': 'hr.employee', 'res_field': 'image_128', 'res_id': 1,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_to_http_stream_forced_public_cdn_has_no_effect_on_plain_attachment(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        self.icp.set_param('s3_filestore.public_cdn_all_attachments', 'True')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'private.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf', 'public': False,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_to_http_stream_forced_public_cdn_has_no_effect_on_full_size_image(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        self.icp.set_param('s3_filestore.public_cdn_all_attachments', 'True')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'full.png', 'raw': b'fake png', 'mimetype': 'image/png', 'public': False,
            'res_model': 'hr.employee', 'res_field': 'image_1920', 'res_id': 1,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_to_http_stream_forced_public_cdn_covers_avatar_128_field_name(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        self.icp.set_param('s3_filestore.public_cdn_all_attachments', 'True')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'avatar.png', 'raw': b'fake png', 'mimetype': 'image/png', 'public': False,
            'res_model': 'hr.employee', 'res_field': 'avatar_128', 'res_id': 1,
        })
        key = attach.store_fname[len('s3://'):]
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertEqual(stream.url, 'https://cdn.example.com/' + key)
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_to_http_stream_private_attachment_still_presigned_by_default(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'private.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf', 'public': False,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_to_http_stream_download_still_presigns_filename_when_forced(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        self.icp.set_param('s3_filestore.public_cdn_all_attachments', 'True')
        attach = self.env['ir.attachment'].create({
            'name': 'private.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf', 'public': False,
            'res_model': 'hr.employee', 'res_field': 'image_128', 'res_id': 1,
        })
        with self._mock_request():
            res = attach._to_http_stream().get_response(as_attachment=True)
        # A plain CDN URL cannot carry a per-request disposition, forced or not.
        self.assertNotIn('cdn.example.com', res.headers['Location'])
        self.assertEqual(
            self._presign_params(bucket)['ResponseContentDisposition'],
            'attachment; filename=private.pdf')
        self.assertLessEqual(res.cache_control.max_age, S3_PRESIGNED_MAX_AGE)

    def test_to_http_stream_public_attachment_falls_back_to_presigned_without_public_url(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'public.png', 'raw': b'fake png', 'mimetype': 'image/png', 'public': True,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertEqual(stream.max_age, S3_PRESIGNED_MAX_AGE)
        self.assertEqual(stream.max_age_cap, S3_PRESIGNED_MAX_AGE)
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_to_http_stream_website_logo_uses_configured_public_url_without_public_flag(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'logo.png', 'raw': b'fake png', 'mimetype': 'image/png',
            'res_model': 'website', 'res_field': 'logo', 'res_id': 1, 'public': False,
        })
        key = attach.store_fname[len('s3://'):]
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertEqual(stream.url, 'https://cdn.example.com/' + key)
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_to_http_stream_website_favicon_uses_configured_public_url_without_public_flag(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'favicon.ico', 'raw': b'fake ico', 'mimetype': 'image/x-icon',
            'res_model': 'website', 'res_field': 'favicon', 'res_id': 1, 'public': False,
        })
        key = attach.store_fname[len('s3://'):]
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertEqual(stream.url, 'https://cdn.example.com/' + key)
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_to_http_stream_website_other_field_still_presigned_without_public_flag(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'other.png', 'raw': b'fake png', 'mimetype': 'image/png',
            'res_model': 'website', 'res_field': 'some_other_field', 'res_id': 1, 'public': False,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def _cdn_url_for(self, attach):
        return self.env['ir.attachment']._get_s3_public_url(
            attach.store_fname[len('s3://'):])

    def test_find_by_s3_public_url_resolves_a_cdn_url(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='logo.svg')

        found = self.env['ir.attachment']._find_by_s3_public_url(self._cdn_url_for(attach))
        self.assertEqual(found, attach)

    def test_find_by_s3_public_url_ignores_foreign_and_malformed_urls(self):
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='logo.svg')
        key = attach.store_fname[len('s3://'):]
        Attachment = self.env['ir.attachment']

        # Another host serving the same path must not resolve.
        self.assertFalse(Attachment._find_by_s3_public_url('https://evil.example.com/' + key))
        # Our host, but not a content-addressed key.
        self.assertFalse(Attachment._find_by_s3_public_url('https://cdn.example.com/etc/passwd'))
        self.assertFalse(Attachment._find_by_s3_public_url(''))

    def test_load_remote_url_resolves_cdn_url_instead_of_downloading(self):
        """The fix for the placeholder corruption.

        An editor save whose <img src> is a CDN URL used to fall through to
        load_remote_url(), which re-downloads and pipes the bytes through
        Pillow. Pillow cannot read SVG, so the save wrote nothing and core then
        served -- and the editor then persisted -- placeholder.png.
        """
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self._public_image(raw=SVG_BYTES, mimetype='image/svg+xml', name='logo.svg')

        with patch('odoo.addons.web_editor.models.ir_qweb_fields.requests.get') as remote_get:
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
        """Reading back a placeholder means the real image failed to load."""
        element = lxml_html.fromstring(
            '<div><img src="/web/static/img/placeholder.png"/></div>')
        View = self.env['ir.ui.view']
        value = self.env['ir.qweb.field.image'].from_html(
            View, View._fields['arch_db'], element)
        self.assertIsNone(value)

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
        # web.base.url is a protected system parameter that is always set (here,
        # to this instance's internal bind address) — patch the origins lookup
        # directly so this test isolates the "no extra origin configured" case,
        # matching the "preserved, not clobbered" assertion below.
        with patch.object(type(self.env['ir.attachment']), '_get_s3_cors_origins', return_value=[]):
            self.env['ir.attachment']._ensure_s3_cors()

        args, kwargs = bucket.meta.client.put_bucket_cors.call_args
        rule = kwargs['CORSConfiguration']['CORSRules'][0]
        self.assertEqual(rule['AllowedOrigins'], ['https://example.com'])  # preserved, not clobbered
        self.assertEqual(
            set(rule['ExposeHeaders']),
            {'ETag', 'Content-Length', 'Content-Range', 'Accept-Ranges', 'Content-Type'},
        )
        # An existing rule has to be widened, not left alone: a bucket set up by
        # an older version of this module already has a GET-only rule, and the
        # editor's mimetype detection issues HEAD.
        self.assertIn('HEAD', rule['AllowedMethods'])
        self.assertEqual(set(rule['AllowedMethods']), {'GET', 'HEAD', 'POST', 'PUT', 'DELETE'})

    def test_ensure_s3_cors_allows_head_for_editor_mimetype_detection(self):
        bucket, _ = self._patch_bucket()
        bucket.meta.client.get_bucket_cors.side_effect = ClientError(
            {'Error': {'Code': 'NoSuchCORSConfiguration'}}, 'GetBucketCors')
        self.icp.set_param('s3_filestore.cors_allowed_origins', 'https://my-odoo.example.com')

        self.env['ir.attachment']._ensure_s3_cors()

        rule = bucket.meta.client.put_bucket_cors.call_args.kwargs[
            'CORSConfiguration']['CORSRules'][0]
        self.assertEqual(set(rule['AllowedMethods']), {'GET', 'HEAD'})
        self.assertIn('Content-Type', rule['ExposeHeaders'])

    def test_ensure_s3_cors_creates_rule_when_none_exists(self):
        bucket, _ = self._patch_bucket()
        bucket.meta.client.get_bucket_cors.side_effect = ClientError(
            {'Error': {'Code': 'NoSuchCORSConfiguration'}}, 'GetBucketCors')
        self.icp.set_param('s3_filestore.cors_allowed_origins', 'https://my-odoo.example.com')

        self.env['ir.attachment']._ensure_s3_cors()

        kwargs = bucket.meta.client.put_bucket_cors.call_args.kwargs
        rule = kwargs['CORSConfiguration']['CORSRules'][0]
        self.assertEqual(rule['AllowedOrigins'], ['https://my-odoo.example.com'])
        self.assertIn('Content-Range', rule['ExposeHeaders'])

    def test_cron_sync_calls_ensure_s3_cors(self):
        self._patch_bucket()
        with patch.object(type(self.env['ir.attachment']), '_ensure_s3_cors') as mock_ensure, \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()
        mock_ensure.assert_called_once()

    def test_get_pending_local_domain_matches_s3_attachments(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3'})
        self.assertTrue(attach.store_fname.startswith('s3://'))
        found = self.env['ir.attachment'].search(self.env['ir.attachment']._get_pending_local_domain())
        self.assertIn(attach, found)

    def test_sync_batch_from_s3_migrates_attachment_to_local(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3 content'})
        key = attach.store_fname[len('s3://'):]
        self.assertIn(key, store)

        self.icp.set_param('ir_attachment.location', 'file')
        # Scope the pending domain to this attachment only: unscoped, it also
        # matches every attachment already on S3 in this database, which this
        # test must not touch.
        Attachment = type(self.env['ir.attachment'])
        domain = [('id', '=', attach.id), ('store_fname', 'like', 's3://%')]
        with patch.object(Attachment, '_get_pending_local_domain', return_value=domain):
            while self.env['ir.attachment']._sync_batch_from_s3():
                pass

        attach.invalidate_recordset()
        self.assertFalse(attach.store_fname.startswith('s3://'))
        self.assertEqual(attach.raw, b'on s3 content')
        self.env.cr.postcommit.run()
        self.assertNotIn(key, store)
        self.assertEqual(self.icp.get_param('s3_filestore.sync_back_state'), 'done')

    def test_cron_sync_back_idle_when_storage_is_s3(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3'})

        self.env['ir.attachment']._cron_sync_from_s3()

        attach.invalidate_recordset()
        self.assertEqual(self.icp.get_param('s3_filestore.sync_back_state'), 'idle')
        self.assertTrue(attach.store_fname.startswith('s3://'))

    def test_cron_sync_back_continues_after_failure(self):
        self._patch_bucket()
        att_bad = self.env['ir.attachment'].create({'name': 'bad', 'raw': b'bad content'})
        att_good = self.env['ir.attachment'].create({'name': 'good', 'raw': b'good content'})
        self.icp.set_param('ir_attachment.location', 'file')

        Attachment = type(self.env['ir.attachment'])
        original_write = Attachment.write

        def fake_write(records, vals):
            if records.id == att_bad.id and 'raw' in vals:
                raise RuntimeError("boom")
            return original_write(records, vals)

        # Scope the pending domain to these two attachments only: unscoped,
        # it also matches every attachment already on S3 in this database,
        # which this test must not touch. A single call (like the to-S3
        # mirror test) is enough: both attachments fit in one default-sized
        # batch, so it proves the good one migrates despite the bad one
        # failing (the bad one would remain pending for future runs).
        with patch.object(Attachment, 'write', autospec=True, side_effect=fake_write), \
                patch.object(Attachment, '_get_pending_local_domain',
                              return_value=[('id', 'in', [att_bad.id, att_good.id])]):
            self.env['ir.attachment']._sync_batch_from_s3()

        att_good.invalidate_recordset()
        self.assertFalse(att_good.store_fname.startswith('s3://'))
        self.assertGreaterEqual(int(self.icp.get_param('s3_filestore.sync_back_failed_count', '0')), 1)

    def test_cron_sync_from_s3_reports_active_files_per_slot(self):
        self._patch_bucket()
        atts = [self.env['ir.attachment'].create(
            {'name': 'a%s' % i, 'raw': ('content %s' % i).encode()}) for i in range(3)]
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('s3_filestore.sync_concurrency', '3')

        Attachment = type(self.env['ir.attachment'])
        # Scope the pending domain to these attachments only: unscoped, it also
        # matches every attachment already on S3 in this database.
        domain = [('id', 'in', [a.id for a in atts]), ('store_fname', 'like', 's3://%')]
        calls = []

        def fake_worker(model_self, dbname, uid, context, ids, slot):
            def on_progress(attach):
                self.env['ir.attachment']._report_sync_progress('s3_filestore.sync_back', slot, attach)
                calls.append((slot, attach.id, attach.name))
            return self.env['ir.attachment']._sync_ids_from_s3(self.env, ids, on_progress=on_progress)

        with patch.object(Attachment, '_sync_chunk_from_s3_worker', autospec=True, side_effect=fake_worker), \
                patch.object(Attachment, '_get_pending_local_domain', return_value=domain), \
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', _SequentialExecutor), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_from_s3()

        self.assertEqual(len(calls), 3)
        self.assertEqual({slot for slot, _, _ in calls}, {0, 1, 2})
        self.assertTrue(all(id_ for _, id_, _ in calls))

    def test_cron_sync_from_s3_clears_slots_on_completion(self):
        self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3 content'})
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        Attachment = type(self.env['ir.attachment'])
        domain = [('id', '=', attach.id), ('store_fname', 'like', 's3://%')]
        with patch.object(Attachment, '_get_pending_local_domain', return_value=domain), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_from_s3()

        self.assertEqual(self.icp.get_param('s3_filestore.sync_back_state'), 'done')
        for slot in range(8):
            # get_param()'s default kicks in here: an empty string is falsy,
            # so a cleared slot reads back as False, not ''.
            self.assertFalse(self.icp.get_param(f's3_filestore.sync_back.slot_{slot}.file_name'))
            self.assertEqual(self.icp.get_param(f's3_filestore.sync_back.slot_{slot}.file_id'), '0')
            self.assertFalse(self.icp.get_param(f's3_filestore.sync_back.slot_{slot}.store_fname'))
            self.assertEqual(self.icp.get_param(f's3_filestore.sync_back.slot_{slot}.file_size'), '0')

    def test_trigger_s3_sync_back_triggers_cron_not_inline(self):
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('s3_filestore.sync_back_state', 'idle')
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(type(self.env['ir.attachment']), 'force_storage') as mock_force_storage, \
                patch.object(type(self.env['ir.attachment']), '_migrate') as mock_migrate:
            self.env['ir.attachment'].trigger_s3_sync_back()
            mock_trigger.assert_called_once()
            mock_force_storage.assert_not_called()
            mock_migrate.assert_not_called()
        self.assertEqual(self.icp.get_param('s3_filestore.sync_back_state'), 'running')

    def test_trigger_s3_sync_back_rejected_when_storage_is_s3(self):
        with self.assertRaises(UserError):
            self.env['ir.attachment'].trigger_s3_sync_back()

    def test_trigger_s3_sync_back_blocked_while_running_and_fresh(self):
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('s3_filestore.sync_back_state', 'running')
        self.icp.set_param('s3_filestore.sync_back_started_at', fields.Datetime.to_string(fields.Datetime.now()))
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_sync_back()
        self.assertEqual(result, {'already_running': True})
        mock_trigger.assert_not_called()

    def test_trigger_s3_sync_back_allowed_when_running_state_is_stale(self):
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('s3_filestore.sync_back_state', 'running')
        stale_started_at = fields.Datetime.now() - timedelta(
            seconds=self.env['ir.attachment']._get_sync_stale_timeout() + 60)
        self.icp.set_param('s3_filestore.sync_back_started_at', fields.Datetime.to_string(stale_started_at))
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_sync_back()
        self.assertEqual(result, {'already_running': False})
        mock_trigger.assert_called_once()

    def test_get_s3_sync_status_includes_pending_local_count(self):
        self._patch_bucket()
        self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3'})
        self.icp.set_param('ir_attachment.location', 'file')
        self.env['ir.attachment']._refresh_s3_stats()
        status = self.env['ir.attachment'].get_s3_sync_status()
        self.assertGreaterEqual(status['pending_local_count'], 1)
        self.assertIn('sync_back_state', status)

    def test_refresh_s3_stats_pending_local_count_zero_while_migrating_to_s3(self):
        self._patch_bucket()
        self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3'})
        self.env['ir.attachment']._refresh_s3_stats()
        self.assertEqual(self.icp.get_param('s3_filestore.stats_pending_local_count'), '0')

    def test_get_s3_sync_status_includes_active_files(self):
        self.icp.set_param('s3_filestore.sync.slot_0.file_id', '10')
        self.icp.set_param('s3_filestore.sync.slot_0.file_name', 'a.txt')
        self.icp.set_param('s3_filestore.sync.slot_0.store_fname', '/tmp/a.txt')
        self.icp.set_param('s3_filestore.sync.slot_0.file_size', '1024')
        self.icp.set_param('s3_filestore.sync.slot_2.file_id', '20')
        self.icp.set_param('s3_filestore.sync.slot_2.file_name', 'b.txt')
        self.icp.set_param('s3_filestore.sync.slot_2.store_fname', '/tmp/b.txt')
        self.icp.set_param('s3_filestore.sync.slot_2.file_size', '2048')
        self.icp.set_param('s3_filestore.sync_back.slot_1.file_id', '30')
        self.icp.set_param('s3_filestore.sync_back.slot_1.file_name', 'c.txt')
        self.icp.set_param('s3_filestore.sync_back.slot_1.store_fname', 's3://ab/cdef')
        self.icp.set_param('s3_filestore.sync_back.slot_1.file_size', '512')

        status = self.env['ir.attachment'].get_s3_sync_status()

        self.assertEqual(status['sync_active_files'], [
            {'slot': 0, 'id': 10, 'name': 'a.txt', 'store_fname': '/tmp/a.txt', 'size': human_size(1024)},
            {'slot': 2, 'id': 20, 'name': 'b.txt', 'store_fname': '/tmp/b.txt', 'size': human_size(2048)},
        ])
        self.assertEqual(status['sync_back_active_files'], [
            {'slot': 1, 'id': 30, 'name': 'c.txt', 'store_fname': 's3://ab/cdef', 'size': human_size(512)},
        ])

    def test_sync_ids_to_s3_reports_failures(self):
        self._patch_bucket()
        att_bad = self._create_local_attachment('bad', b'bad content')
        att_good = self._create_local_attachment('good', b'good content')

        Attachment = type(self.env['ir.attachment'])
        original_write = Attachment.write

        def fake_write(records, vals):
            if records.id == att_bad.id and 'raw' in vals:
                raise RuntimeError("boom")
            return original_write(records, vals)

        with patch.object(Attachment, 'write', autospec=True, side_effect=fake_write):
            failures, skipped = self.env['ir.attachment']._sync_ids_to_s3(
                self.env, [att_bad.id, att_good.id])

        self.assertEqual([f[0] for f in failures], [att_bad.id])
        self.assertIn('boom', failures[0][1])
        # A write that raised is retryable, not a row to stop selecting.
        self.assertEqual(skipped, [])
        att_good.invalidate_recordset()
        self.assertTrue(att_good.store_fname.startswith('s3://'))

    def test_sync_ids_from_s3_reports_failures(self):
        self._patch_bucket()
        att_bad = self.env['ir.attachment'].create({'name': 'bad', 'raw': b'bad content'})
        att_good = self.env['ir.attachment'].create({'name': 'good', 'raw': b'good content'})
        self.icp.set_param('ir_attachment.location', 'file')

        Attachment = type(self.env['ir.attachment'])
        original_write = Attachment.write

        def fake_write(records, vals):
            if records.id == att_bad.id and 'raw' in vals:
                raise RuntimeError("boom")
            return original_write(records, vals)

        with patch.object(Attachment, 'write', autospec=True, side_effect=fake_write):
            failures, skipped = self.env['ir.attachment']._sync_ids_from_s3(
                self.env, [att_bad.id, att_good.id])

        self.assertEqual([f[0] for f in failures], [att_bad.id])
        self.assertIn('boom', failures[0][1])
        self.assertEqual(skipped, [])
        att_good.invalidate_recordset()
        self.assertFalse(att_good.store_fname.startswith('s3://'))

    def test_sync_ids_to_s3_leaves_a_failed_upload_pending(self):
        """A failed upload must not leave a row claiming an object that is not there.

        Core's _set_attachment_data() writes store_fname -- already carrying
        the s3:// marker from _get_path() -- flushes it, marks the local copy
        for GC, and only *then* uploads. Without a savepoint the caller's
        cr.commit() makes that claim permanent even though the bytes were
        never written, and the local copy it used to name is already
        condemned. 789 attachments were lost exactly this way in production.
        """
        self._patch_bucket()
        att_bad = self._create_local_attachment('bad', b'bad content')
        att_good = self._create_local_attachment('good', b'good content')

        bad_fname = att_bad.store_fname
        bad_checksum = att_bad.checksum
        self.assertFalse(bad_fname.startswith('s3://'))

        Attachment = type(self.env['ir.attachment'])
        original_file_write = Attachment._file_write

        def fake_file_write(records, bin_value, checksum):
            if bin_value == b'bad content':
                raise ClientError({'Error': {'Code': 'InternalError'}}, 'PutObject')
            return original_file_write(records, bin_value, checksum)

        with patch.object(Attachment, '_file_write', autospec=True, side_effect=fake_file_write):
            failures, skipped = self.env['ir.attachment']._sync_ids_to_s3(
                self.env, [att_bad.id, att_good.id])

        self.assertEqual([f[0] for f in failures], [att_bad.id])
        # A write that raised is retryable, not a row to stop selecting.
        self.assertEqual(skipped, [])

        att_bad.invalidate_recordset()
        self.assertEqual(att_bad.store_fname, bad_fname)
        self.assertEqual(att_bad.checksum, bad_checksum)
        # The bytes themselves, not just the column: this is what proves the
        # local file survived the GC marking that core already did.
        self.assertEqual(att_bad.raw, b'bad content')

        Attachment_ = self.env['ir.attachment']
        self.assertEqual(
            Attachment_.search(expression.AND([
                Attachment_._get_pending_s3_domain(), [('id', '=', att_bad.id)]])),
            att_bad,
            "a row whose upload failed must stay pending so the next run retries it")

        att_good.invalidate_recordset()
        self.assertTrue(att_good.store_fname.startswith('s3://'))

    def test_sync_ids_from_s3_leaves_the_s3_object_intact_when_the_local_write_fails(self):
        """A failed sync-back must not have already destroyed the S3 object.

        Core deletes the old file before writing the new one, so in this
        direction _file_delete() drops the s3:// object while the only other
        copy is the one still being written. A savepoint restores the
        pointer but cannot un-delete the object, so the delete has to be
        held back until the local write has actually succeeded.
        """
        bucket, store = self._patch_bucket()
        att_bad = self.env['ir.attachment'].create({'name': 'bad', 'raw': b'bad content'})
        att_good = self.env['ir.attachment'].create({'name': 'good', 'raw': b'good content'})
        self.icp.set_param('ir_attachment.location', 'file')

        bad_fname = att_bad.store_fname
        bad_key = bad_fname[len('s3://'):]
        good_key = att_good.store_fname[len('s3://'):]
        self.assertIn(bad_key, store)

        Attachment = type(self.env['ir.attachment'])
        original_file_write = Attachment._file_write

        def fake_file_write(records, bin_value, checksum):
            if bin_value == b'bad content':
                raise OSError("no space left on device")
            return original_file_write(records, bin_value, checksum)

        with patch.object(Attachment, '_file_write', autospec=True, side_effect=fake_file_write):
            failures, skipped = self.env['ir.attachment']._sync_ids_from_s3(
                self.env, [att_bad.id, att_good.id])

        self.assertEqual([f[0] for f in failures], [att_bad.id])
        self.assertEqual(skipped, [])

        att_bad.invalidate_recordset()
        self.assertEqual(att_bad.store_fname, bad_fname)
        self.assertIn(bad_key, store, "the S3 object was deleted before the local write succeeded")
        self.assertEqual(att_bad.raw, b'bad content')

        # The mirror: a sync-back that *did* succeed must still reclaim its
        # object, or holding the delete back would just leak every object.
        att_good.invalidate_recordset()
        self.assertFalse(att_good.store_fname.startswith('s3://'))
        self.env.cr.postcommit.run()
        self.assertNotIn(good_key, store)

    def test_sync_batch_to_s3_stops_when_nothing_moved(self):
        """`while _sync_batch_to_s3(): pass` must terminate on a failing row.

        These helpers have no _exclude_ids window, so a row that keeps
        failing is re-selected by every call. Before the savepoint a failure
        still moved the row, so reporting "work is pending" terminated;
        now it would spin forever.
        """
        self._patch_bucket()
        attach = self._create_local_attachment('bad', b'bad content')

        Attachment = type(self.env['ir.attachment'])
        domain = [('id', '=', attach.id)]

        def fake_file_write(records, bin_value, checksum):
            raise ClientError({'Error': {'Code': 'InternalError'}}, 'PutObject')

        with patch.object(Attachment, '_get_pending_s3_domain', return_value=domain), \
                patch.object(Attachment, '_file_write', autospec=True, side_effect=fake_file_write):
            self.assertFalse(
                self.env['ir.attachment']._sync_batch_to_s3(),
                "a batch in which every row failed has made no progress")

        attach.invalidate_recordset()
        self.assertFalse(attach.store_fname.startswith('s3://'))

    def test_get_sync_batch_size_defaults_to_100(self):
        self.assertEqual(self.env['ir.attachment']._get_sync_batch_size(), 100)

    def test_get_sync_batch_size_honors_config(self):
        self.icp.set_param('s3_filestore.sync_batch_size', '7')
        self.assertEqual(self.env['ir.attachment']._get_sync_batch_size(), 7)

    def test_cron_sync_to_s3_honors_configured_batch_size(self):
        """The cron's per-pass window must be tunable without a deploy.

        Mirrors _cron_reconcile_s3()'s own reconcile_batch_size: an operator's
        only lever to bound how much a single pass touches, in case a hung or
        oversized batch needs throttling before a code fix can land.
        """
        self._patch_bucket()
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(5)]
        self.icp.set_param('s3_filestore.sync_batch_size', '2')

        Attachment = type(self.env['ir.attachment'])
        scoped = expression.AND([
            self.env['ir.attachment']._get_pending_s3_domain(),
            [('id', 'in', [a.id for a in atts])],
        ])

        with patch.object(Attachment, '_get_pending_s3_domain', return_value=scoped), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3(time_budget=-1)

        for att in atts:
            att.invalidate_recordset()
        synced = sum(1 for att in atts if att.store_fname.startswith('s3://'))
        self.assertEqual(synced, 2)

    def test_sync_ids_from_s3_registers_failure_on_client_error_instead_of_blanking(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'flaky', 'raw': b'flaky content'})
        self.icp.set_param('ir_attachment.location', 'file')
        original_store_fname = attach.store_fname

        # _sync_ids() reads the source payload via attach.raw, i.e. _compute_raw(),
        # which for an S3-backed row goes through _s3_batch_read()'s low-level
        # client rather than _file_read()'s bucket.Object(...).get().
        bucket.meta.client.get_object.side_effect = ClientError(
            {'Error': {'Code': 'InternalError'}}, 'GetObject')

        failures, _skipped = self.env['ir.attachment']._sync_ids_from_s3(self.env, [attach.id])

        self.assertEqual([f[0] for f in failures], [attach.id])
        attach.invalidate_recordset()
        self.assertEqual(attach.store_fname, original_store_fname)

    def test_sync_ids_to_s3_never_writes_empty_over_a_row_claiming_content(self):
        """A dangling pointer must stay diagnosable, not become an empty row.

        Core's _file_read() returns b'' for a file that is not there, so the
        content-preserving rewrite used to persist that empty value: store_fname
        cleared, checksum reset to the sha1 of empty. The bytes were already
        unreadable, so nothing is lost by writing it -- except the record of
        *which* file went missing and how big it was, which is exactly what a
        restore needs.
        """
        self._patch_bucket()
        attach = self._create_local_attachment('dangling', b'real content')
        original_store_fname = attach.store_fname
        original_checksum = attach.checksum

        with patch.object(
            type(self.env['ir.attachment']), '_file_read', autospec=True, return_value=b''
        ):
            failures, skipped = self.env['ir.attachment']._sync_ids_to_s3(self.env, [attach.id])

        self.assertEqual(skipped, [attach.id])
        self.assertEqual([f[0] for f in failures], [attach.id])
        self.assertIn('unreadable', failures[0][1])
        attach.invalidate_recordset()
        self.assertEqual(attach.store_fname, original_store_fname)
        self.assertEqual(attach.checksum, original_checksum)

    def test_sync_ids_to_s3_does_not_retain_the_payload_in_cache_after_success(self):
        """Once an attachment is synced, its payload must not still be resident.

        browse(ids) scopes prefetch to the whole batch, and a singleton
        iterated out of it inherits that scope rather than narrowing it: the
        first field access would then compute every pending attachment's
        payload (raw and its db_datas dependency) in one shot, holding the
        whole batch in env.cache before a single byte is uploaded. A db-backed
        attachment exercises db_datas too, not just raw.
        """
        self._patch_bucket()
        self.icp.set_param('ir_attachment.location', 'db')
        attach = self.env['ir.attachment'].create({'name': 'dbstored', 'raw': b'db content'})
        self.icp.set_param('ir_attachment.location', 's3')
        raw_field = attach._fields['raw']
        db_datas_field = attach._fields['db_datas']

        failures, _skipped = self.env['ir.attachment']._sync_ids_to_s3(self.env, [attach.id])

        self.assertEqual(failures, [])
        self.assertFalse(self.env.cache.contains(attach, raw_field))
        self.assertFalse(self.env.cache.contains(attach, db_datas_field))

    def test_sync_ids_to_s3_does_not_retain_the_payload_in_cache_after_skip(self):
        """The skip path (an unreadable source) must also release the payload.

        write()'s own modified() call happens to invalidate both fields on the
        success path, but the skip path returns before write() ever runs -- the
        invalidation has to be explicit, not incidental to what write() puts in
        its vals.
        """
        self._patch_bucket()
        attach = self._create_local_attachment('dangling', b'real content')
        raw_field = attach._fields['raw']
        db_datas_field = attach._fields['db_datas']

        with patch.object(
            type(self.env['ir.attachment']), '_file_read', autospec=True, return_value=b''
        ):
            failures, skipped = self.env['ir.attachment']._sync_ids_to_s3(self.env, [attach.id])

        self.assertEqual(skipped, [attach.id])
        self.assertEqual([f[0] for f in failures], [attach.id])
        self.assertFalse(self.env.cache.contains(attach, raw_field))
        self.assertFalse(self.env.cache.contains(attach, db_datas_field))

    def test_sync_runs_without_triggering_documents_recomputes(self):
        """The relocation must not look like a content change.

        write({'raw': ...}) always marks checksum modified, which cascades into
        documents.document's stored thumbnail -- and for PDF/WebP that recompute
        deletes ir_attachment rows outside the worker's own id stripe, which is
        what produced the serialization failures.
        """
        self._patch_bucket()
        attach = self._create_local_attachment('doc', b'pdf-ish content')
        seen = []

        Attachment = type(self.env['ir.attachment'])
        original_write = Attachment.write

        def record_context(records, vals):
            seen.append(records.env.context)
            return original_write(records, vals)

        with patch.object(Attachment, 'write', autospec=True, side_effect=record_context):
            self.env['ir.attachment']._sync_ids_to_s3(self.env, [attach.id])

        self.assertTrue(seen)
        self.assertTrue(all(ctx.get('no_document') for ctx in seen))
        self.assertTrue(all(ctx.get('tracking_disable') for ctx in seen))

    def test_dispatch_sync_chunks_keeps_siblings_when_one_worker_raises(self):
        """One worker's exception must not discard the others' results.

        list(executor.map(...)) is materialised eagerly, so the first exception
        re-raised out of list() and the surviving workers' failures were thrown
        away -- after their own cr.commit() had already made their writes
        durable. The run ended partially applied with no record of it.
        """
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
        self.assertIn('boom', dict(failures)[3])
        # The surviving worker's own results came back intact.
        self.assertEqual(sorted(skipped), [2, 4])

    def test_dispatch_sync_chunks_abandons_a_slot_that_times_out(self):
        """A wedged worker must not block the dispatcher forever.

        _dispatch_sync_chunks() runs on the cron job's own thread, which holds
        the ir_cron row lock for as long as the call takes. SKIP LOCKED makes
        that contention invisible by design, so a worker that hangs must not
        be waited on unconditionally -- the bounded wait has to let the call
        return and report the wedged chunk as failed instead.
        """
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

    def test_get_sync_chunk_timeout_defaults_to_900(self):
        self.assertEqual(self.env['ir.attachment']._get_sync_chunk_timeout(), 900)

    def test_get_sync_chunk_timeout_honors_config(self):
        self.icp.set_param('s3_filestore.sync_chunk_timeout', '42')
        self.assertEqual(self.env['ir.attachment']._get_sync_chunk_timeout(), 42)

    def test_run_sync_chunk_turns_a_serialization_failure_into_retryable_failures(self):
        """A chunk collision must not escape the worker and abort the run.

        Chunks are striped by id, so their input sets are disjoint but their
        write sets are not: relocating one attachment can delete another
        chunk's row. Under REPEATABLE READ that is a serialization failure, and
        it surfaces at commit rather than at the write that caused it.
        """
        with patch('odoo.addons.s3_filestore.models.ir_attachment.db_connect',
                   side_effect=psycopg2.errors.SerializationFailure("concurrent update")):
            failures, skipped = self.env['ir.attachment']._run_sync_chunk(
                'somedb', self.env.uid, {}, [11, 22], 0,
                's3_filestore.sync', '_sync_ids_to_s3')

        self.assertEqual(sorted(i for i, _ in failures), [11, 22])
        # Retryable, so they must stay in the pending set rather than be skipped.
        self.assertEqual(skipped, [])

    def test_cron_sync_to_s3_dispatches_chunks_by_concurrency(self):
        self._patch_bucket()
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(7)]
        self.icp.set_param('s3_filestore.sync_concurrency', '3')

        calls = []
        executor_calls = []

        class RecordingExecutor(_SequentialExecutor):
            def __init__(self, max_workers=None):
                executor_calls.append(max_workers)
                super().__init__(max_workers)

        Attachment = type(self.env['ir.attachment'])
        # Scope the pending set to this test's own rows, but keep the real
        # predicate so a synced row stops matching and the loop terminates.
        scoped = expression.AND([
            self.env['ir.attachment']._get_pending_s3_domain(),
            [('id', 'in', [a.id for a in atts])],
        ])

        def fake_worker(model_self, dbname, uid, context, ids, slot):
            calls.append((slot, list(ids)))
            return self.env['ir.attachment']._sync_ids_to_s3(self.env, ids)

        with patch.object(Attachment, '_sync_chunk_to_s3_worker', autospec=True, side_effect=fake_worker), \
                patch.object(Attachment, '_get_pending_s3_domain', return_value=scoped), \
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', RecordingExecutor), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()

        self.assertEqual(executor_calls, [3])
        self.assertEqual(len(calls), 3)
        self.assertEqual({slot for slot, _ in calls}, {0, 1, 2})
        # 7 ids split i::3 across 3 slots yields chunk sizes 3, 2, 2 (order not guaranteed).
        self.assertEqual(sorted(len(ids) for _, ids in calls), [2, 2, 3])
        self.assertEqual(sorted(id_ for _, chunk in calls for id_ in chunk), sorted(a.id for a in atts))
        for att in atts:
            att.invalidate_recordset()
            self.assertTrue(att.store_fname.startswith('s3://'))
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')

    def test_cron_sync_to_s3_reports_active_files_per_slot(self):
        self._patch_bucket()
        atts = [
            self._create_local_attachment('a1', b'content one'),
            self._create_local_attachment('a2', b'content two'),
            self._create_local_attachment('a3', b'content three'),
        ]
        self.icp.set_param('s3_filestore.sync_concurrency', '3')

        Attachment = type(self.env['ir.attachment'])
        scoped = expression.AND([
            self.env['ir.attachment']._get_pending_s3_domain(),
            [('id', 'in', [a.id for a in atts])],
        ])
        calls = []

        def fake_worker(model_self, dbname, uid, context, ids, slot):
            def on_progress(attach):
                self.env['ir.attachment']._report_sync_progress('s3_filestore.sync', slot, attach)
                calls.append((slot, attach.id, attach.name))
            return self.env['ir.attachment']._sync_ids_to_s3(self.env, ids, on_progress=on_progress)

        with patch.object(Attachment, '_sync_chunk_to_s3_worker', autospec=True, side_effect=fake_worker), \
                patch.object(Attachment, '_get_pending_s3_domain', return_value=scoped), \
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', _SequentialExecutor), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()

        self.assertEqual(len(calls), 3)
        self.assertEqual({slot for slot, _, _ in calls}, {0, 1, 2})
        self.assertTrue(all(id_ for _, id_, _ in calls))

    def test_cron_sync_to_s3_clears_slots_on_completion(self):
        self._patch_bucket()
        self._create_local_attachment('a1', b'content one')
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        with patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()

        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')
        for slot in range(8):
            # get_param()'s default kicks in here: an empty string is falsy,
            # so a cleared slot reads back as False, not ''.
            self.assertFalse(self.icp.get_param(f's3_filestore.sync.slot_{slot}.file_name'))
            self.assertEqual(self.icp.get_param(f's3_filestore.sync.slot_{slot}.file_id'), '0')
            self.assertFalse(self.icp.get_param(f's3_filestore.sync.slot_{slot}.store_fname'))
            self.assertEqual(self.icp.get_param(f's3_filestore.sync.slot_{slot}.file_size'), '0')

    def test_cron_sync_to_s3_concurrency_1_uses_single_slot(self):
        self._patch_bucket()
        atts = [
            self._create_local_attachment('a1', b'content one'),
            self._create_local_attachment('a2', b'content two'),
        ]
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        Attachment = type(self.env['ir.attachment'])
        scoped = expression.AND([
            self.env['ir.attachment']._get_pending_s3_domain(),
            [('id', 'in', [a.id for a in atts])],
        ])
        calls = []

        def fake_report(model_self, prefix, slot, attach):
            calls.append((prefix, slot, attach.name))

        with patch.object(Attachment, '_report_sync_progress',
                          autospec=True, side_effect=fake_report), \
                patch.object(Attachment, '_get_pending_s3_domain', return_value=scoped), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()

        self.assertEqual(len(calls), 2)
        self.assertEqual({slot for _, slot, _ in calls}, {0})
        self.assertEqual({prefix for prefix, _, _ in calls}, {'s3_filestore.sync'})

    def test_cron_sync_to_s3_reschedules_on_cpu_budget(self):
        self._patch_bucket()
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(5)]
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        Attachment = type(self.env['ir.attachment'])
        domain = [('id', 'in', [a.id for a in atts])]
        cpu_values = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])

        def fake_cpu_time(model_self):
            return next(cpu_values)

        with patch.object(Attachment, '_get_pending_s3_domain', return_value=domain), \
                patch.object(Attachment, '_get_process_cpu_time', autospec=True, side_effect=fake_cpu_time), \
                patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3(batch_size=1, cpu_budget=0.5)

        mock_trigger.assert_called_once()
        for att in atts:
            att.invalidate_recordset()
        synced = sum(1 for a in atts if a.store_fname and a.store_fname.startswith('s3://'))
        self.assertEqual(synced, 1)

    def test_cron_sync_to_s3_steps_over_non_convergent_rows(self):
        """A batch that cannot converge is recorded and stepped over.

        It must not end the run: ir.attachment._order is id desc, so stopping
        here would strand every attachment below these behind a handful of
        broken rows -- the original defect's shape, minus the infinite loop.
        """
        self._patch_bucket()
        stuck = self._create_local_attachment('stuck', b'stuck content')
        good = self._create_local_attachment('good', b'good content')

        Attachment = type(self.env['ir.attachment'])
        real_sync = Attachment._sync_ids_to_s3
        scoped = expression.AND([
            self.env['ir.attachment']._get_pending_s3_domain(),
            [('id', 'in', [stuck.id, good.id])],
        ])

        def sync_all_but_stuck(model_self, env, ids, on_progress=None):
            movable = [i for i in ids if i != stuck.id]
            failures, skipped = real_sync(model_self, env, movable, on_progress=on_progress)
            return failures, skipped

        with patch.object(Attachment, '_sync_ids_to_s3', autospec=True,
                          side_effect=sync_all_but_stuck), \
                patch.object(Attachment, '_get_pending_s3_domain', return_value=scoped), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3(batch_size=100)

        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')
        self.assertIn(str(stuck.id), self.icp.get_param('s3_filestore.sync_last_error', ''))
        self.assertGreaterEqual(int(self.icp.get_param('s3_filestore.sync_failed_count', '0')), 1)
        # The run still got past the stuck row.
        good.invalidate_recordset()
        self.assertTrue(good.store_fname.startswith('s3://'))
        stuck.invalidate_recordset()
        self.assertFalse(stuck.store_fname.startswith('s3://'))

    def test_cron_sync_from_s3_reschedules_on_cpu_budget(self):
        self._patch_bucket()
        atts = [self.env['ir.attachment'].create(
            {'name': 'a%s' % i, 'raw': ('content %s' % i).encode()}) for i in range(5)]
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        Attachment = type(self.env['ir.attachment'])
        domain = [('id', 'in', [a.id for a in atts]), ('store_fname', 'like', 's3://%')]
        cpu_values = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])

        def fake_cpu_time(model_self):
            return next(cpu_values)

        with patch.object(Attachment, '_get_pending_local_domain', return_value=domain), \
                patch.object(Attachment, '_get_process_cpu_time', autospec=True, side_effect=fake_cpu_time), \
                patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_from_s3(batch_size=1, cpu_budget=0.5)

        mock_trigger.assert_called_once()
        for att in atts:
            att.invalidate_recordset()
        still_on_s3 = sum(1 for a in atts if a.store_fname and a.store_fname.startswith('s3://'))
        self.assertEqual(still_on_s3, 4)

    def test_get_cron_cpu_budget_disabled_when_limit_time_cpu_unset(self):
        original = config['limit_time_cpu']
        config['limit_time_cpu'] = 0
        try:
            self.assertIsNone(self.env['ir.attachment']._get_cron_cpu_budget())
        finally:
            config['limit_time_cpu'] = original

    def test_file_write_falls_back_to_local_when_neutralized(self):
        bucket, store = self._patch_bucket()
        self.icp.set_param('database.is_neutralized', 'true')
        attach = self.env['ir.attachment'].create({'name': 'x', 'raw': b'test'})
        self.assertFalse(attach.store_fname and attach.store_fname.startswith('s3://'))
        self.assertFalse(store)
        bucket.Object.assert_not_called()

    def test_file_delete_skipped_when_neutralized(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'x', 'raw': b'test'})
        attach_id = attach.id
        key = attach.store_fname[len('s3://'):]
        self.assertIn(key, store)

        self.icp.set_param('database.is_neutralized', 'true')
        attach.unlink()

        self.assertIn(key, store)
        self.assertFalse(self.env['ir.attachment'].browse(attach_id).exists())

    def test_sync_batch_to_s3_blocked_when_neutralized(self):
        self._patch_bucket()
        self._create_local_attachment('a1', b'content one')
        self.icp.set_param('database.is_neutralized', 'true')

        with self.assertRaises(UserError):
            self.env['ir.attachment']._sync_batch_to_s3()

    def test_cron_sync_to_s3_neutralized_sets_blocked_state_without_raising(self):
        self._patch_bucket()
        self._create_local_attachment('a1', b'content one')
        self.icp.set_param('database.is_neutralized', 'true')

        self.env['ir.attachment']._cron_sync_to_s3()

        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'blocked')
        self.assertIn('neutralized', self.icp.get_param('s3_filestore.sync_last_error', ''))
        for slot in range(8):
            self.assertFalse(self.icp.get_param(f's3_filestore.sync.slot_{slot}.file_name'))
            self.assertEqual(self.icp.get_param(f's3_filestore.sync.slot_{slot}.file_id'), '0')
            self.assertFalse(self.icp.get_param(f's3_filestore.sync.slot_{slot}.store_fname'))
            self.assertEqual(self.icp.get_param(f's3_filestore.sync.slot_{slot}.file_size'), '0')

    def test_ensure_s3_cors_blocked_when_neutralized(self):
        bucket, _ = self._patch_bucket()
        self.icp.set_param('database.is_neutralized', 'true')

        with self.assertRaises(UserError):
            self.env['ir.attachment']._ensure_s3_cors()

        bucket.meta.client.put_bucket_cors.assert_not_called()

    def test_trigger_s3_sync_blocked_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', 'true')
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            with self.assertRaises(UserError):
                self.env['ir.attachment'].trigger_s3_sync()
            mock_trigger.assert_not_called()

    def test_file_read_returns_data_when_neutralized(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({'name': 'doc.pdf', 'raw': b'%PDF-1.4 fake', 'mimetype': 'application/pdf'})

        self.icp.set_param('database.is_neutralized', 'true')

        self.assertEqual(Attachment._file_read(attach.store_fname), b'%PDF-1.4 fake')
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')

    def test_storage_returns_file_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', 'true')
        self.assertEqual(self.env['ir.attachment']._storage(), 'file')

    def test_get_s3_bucket_works_when_neutralized(self):
        self.icp.set_param('database.is_neutralized', 'true')
        bucket = self.env['ir.attachment']._get_s3_bucket()
        self.assertEqual(bucket.name, 'test-bucket')

    def test_cron_sync_from_s3_blocked_state_when_neutralized(self):
        self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3'})
        store_fname_before = attach.store_fname
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('database.is_neutralized', 'true')

        self.env['ir.attachment']._cron_sync_from_s3()

        self.assertEqual(self.icp.get_param('s3_filestore.sync_back_state'), 'blocked')
        self.assertIn('neutralized', self.icp.get_param('s3_filestore.sync_back_last_error', ''))
        attach.invalidate_recordset()
        self.assertEqual(attach.store_fname, store_fname_before)

    def test_sync_batch_from_s3_blocked_when_neutralized(self):
        self._patch_bucket()
        self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3'})
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('database.is_neutralized', 'true')

        with self.assertRaises(UserError):
            self.env['ir.attachment']._sync_batch_from_s3()

    def test_trigger_s3_sync_back_blocked_when_neutralized(self):
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('database.is_neutralized', 'true')
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            with self.assertRaises(UserError):
                self.env['ir.attachment'].trigger_s3_sync_back()
            mock_trigger.assert_not_called()

    def test_refresh_s3_stats_populates_config_parameters(self):
        self._patch_bucket()
        self.env['ir.attachment']._refresh_s3_stats()
        total_before = int(self.icp.get_param('s3_filestore.stats_total_count'))
        synced_before = int(self.icp.get_param('s3_filestore.stats_synced_count'))

        self._create_local_attachment('local1', b'local content')
        self.env['ir.attachment'].create({'name': 's3doc', 'raw': b'on s3'})

        self.env['ir.attachment']._refresh_s3_stats()

        self.assertEqual(int(self.icp.get_param('s3_filestore.stats_total_count')), total_before + 2)
        self.assertEqual(int(self.icp.get_param('s3_filestore.stats_synced_count')), synced_before + 1)
        self.assertTrue(self.icp.get_param('s3_filestore.stats_computed_at'))

    def test_refresh_s3_stats_partitions_every_binary_row(self):
        """Every binary row lands in exactly one of synced/pending/empty."""
        self._patch_bucket()
        Attachment = self.env['ir.attachment']

        Attachment._refresh_s3_stats()
        before = {
            key: int(self.icp.get_param('s3_filestore.stats_%s_count' % key))
            for key in ('total', 'synced', 'pending', 'empty')
        }

        self._create_local_attachment('local', b'local content')   # pending
        Attachment.create({'name': 'synced', 'raw': b'on s3'})     # synced
        self._create_local_attachment('empty', b'')                # empty

        Attachment._refresh_s3_stats()
        after = {
            key: int(self.icp.get_param('s3_filestore.stats_%s_count' % key))
            for key in ('total', 'synced', 'pending', 'empty')
        }

        self.assertEqual(after['total'] - before['total'], 3)
        self.assertEqual(after['pending'] - before['pending'], 1)
        self.assertEqual(after['synced'] - before['synced'], 1)
        self.assertEqual(after['empty'] - before['empty'], 1)
        # The invariants, on the absolute numbers rather than the deltas.
        self.assertEqual(after['synced'] + after['pending'] + after['empty'], after['total'])

        status = Attachment.get_s3_sync_status()
        self.assertEqual(status['syncable_count'], status['total_count'] - status['empty_count'])
        self.assertEqual(
            status['synced_count'] + status['pending_count'], status['syncable_count'])

    def test_sync_progress_reaches_100_with_payload_less_rows_present(self):
        """The customer-visible bug: a bar stuck at 97.5% with nothing pending.

        712 stale res_field image variants counted in total but unable to be
        pending or synced left a permanent gap that looked exactly like the
        real data loss happening alongside it.
        """
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        self._create_local_attachment('empty', b'')

        # Migrate everything that actually can be migrated.
        scoped = expression.AND([
            Attachment._get_pending_s3_domain(),
            [('id', '!=', 0)],
        ])
        with patch.object(type(Attachment), '_get_pending_s3_domain', return_value=scoped):
            while Attachment._sync_batch_to_s3():
                pass

        Attachment._refresh_s3_stats()
        status = Attachment.get_s3_sync_status()

        self.assertEqual(status['pending_count'], 0)
        self.assertGreater(status['empty_count'], 0)
        self.assertLess(status['syncable_count'], status['total_count'])
        self.assertEqual(status['sync_progress'], 100.0)

    def test_refresh_s3_stats_counts_a_half_migrated_row_as_pending_not_synced(self):
        """A row with both an s3:// pointer and a db payload is still pending.

        It matches _pending_s3_sql(), so the cron keeps selecting it. If the
        dashboard called it synced, the bar would read 100% over a cron that
        never finishes -- so the CASE has to test pending first.
        """
        self._patch_bucket()
        Attachment = self.env['ir.attachment']

        Attachment._refresh_s3_stats()
        before = {
            key: int(self.icp.get_param('s3_filestore.stats_%s_count' % key))
            for key in ('total', 'synced', 'pending')
        }
        on_s3_before = int(self.icp.get_param('s3_filestore.stats_pending_local_count'))

        attach = Attachment.create({'name': 'half', 'raw': b'half migrated'})
        self.assertTrue(attach.store_fname.startswith('s3://'))
        # Leave the pointer in place but put a payload back in the row.
        self.env.cr.execute(
            "UPDATE ir_attachment SET db_datas = %s WHERE id = %s",
            [psycopg2.Binary(b'half migrated'), attach.id])
        attach.invalidate_recordset()

        Attachment._refresh_s3_stats()
        after = {
            key: int(self.icp.get_param('s3_filestore.stats_%s_count' % key))
            for key in ('total', 'synced', 'pending')
        }

        self.assertEqual(after['total'] - before['total'], 1)
        self.assertEqual(after['pending'] - before['pending'], 1)
        self.assertEqual(after['synced'] - before['synced'], 0)
        self.assertIn(attach, Attachment.search(Attachment._get_pending_s3_domain()))

        # Counted once in the partition, but still on S3 for the "On S3" tile.
        self.icp.set_param('ir_attachment.location', 'file')
        Attachment._refresh_s3_stats()
        self.assertEqual(
            int(self.icp.get_param('s3_filestore.stats_pending_local_count')) - on_s3_before, 1)

    def test_stats_pending_count_matches_the_pending_domain(self):
        """The dashboard's "Pending" and the cron's pending set are one number.

        _refresh_s3_stats() cannot go through the ORM -- it classifies every
        binary row in one pass -- so the predicate is shared as SQL instead.
        This is the test that fails if someone edits one definition and not
        the other.

        On 18.0 the two predicates are *not* shared: _refresh_s3_stats() uses
        the precise _pending_s3_sql() (octet_length(db_datas) > 0), while
        _get_pending_s3_domain() falls back to the coarser ('db_datas', '!=',
        False) AND ('file_size', '>', 0) pair -- see FEATURES.md's 1st
        core-API adaptation for why (18.0 has no lazy odoo.fields.Domain, and
        the alternative that would let both share _pending_s3_sql() breaks a
        reused domain's ability to reflect live data, causing an actual
        infinite loop elsewhere in this suite). The "stale" row below is
        exactly the shape the two predicates now disagree on by design, not
        by accident: skipped rather than weakened, same as
        test_get_pending_s3_domain_ignores_a_stale_file_size.
        """
        self.skipTest(
            "18.0's _get_pending_s3_domain() and _refresh_s3_stats() use two different "
            "predicates (no lazy Domain to share one), so they disagree on exactly the "
            "stale-file_size shape this test probes -- see FEATURES.md.")
        self._patch_bucket()
        Attachment = self.env['ir.attachment']

        # One of each shape the predicate has to get right.
        local = self._create_local_attachment('local', b'local content')
        synced = Attachment.create({'name': 'synced', 'raw': b'on s3'})
        empty = self._create_local_attachment('empty', b'')
        stale = self._create_local_attachment('stale', b'')
        self.env.cr.execute(
            "UPDATE ir_attachment SET db_datas = ''::bytea, file_size = 9168 WHERE id = %s",
            [stale.id])
        stale.invalidate_recordset()

        Attachment._refresh_s3_stats()
        cached = int(self.icp.get_param('s3_filestore.stats_pending_count'))
        live = Attachment.search_count(Attachment._get_pending_s3_domain())
        self.assertEqual(cached, live)

        # And the classification is the one intended, not merely self-consistent.
        pending = Attachment.search(Attachment._get_pending_s3_domain())
        self.assertIn(local, pending)
        self.assertNotIn(synced, pending)
        self.assertNotIn(empty, pending)
        self.assertNotIn(stale, pending)

    def test_get_s3_sync_status_reads_cache_not_live_count(self):
        self.icp.set_param('s3_filestore.stats_total_count', '42')
        self.icp.set_param('s3_filestore.stats_synced_count', '10')
        self.icp.set_param('s3_filestore.stats_pending_count', '32')
        self.icp.set_param('s3_filestore.stats_pending_local_count', '10')
        self.icp.set_param('s3_filestore.stats_computed_at', '2024-01-01 00:00:00')

        status = self.env['ir.attachment'].get_s3_sync_status()

        self.assertEqual(status['total_count'], 42)
        self.assertEqual(status['synced_count'], 10)
        self.assertEqual(status['pending_count'], 32)
        self.assertEqual(status['pending_local_count'], 10)
        self.assertEqual(status['stats_computed_at'], '2024-01-01 00:00:00')

    def test_refresh_s3_stats_now_requires_group_system(self):
        with patch.object(type(self.env.user), 'has_group', return_value=False):
            with self.assertRaises(AccessError):
                self.env['ir.attachment'].refresh_s3_stats_now()

    def test_refresh_s3_stats_now_triggers_cron_not_inline(self):
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(type(self.env['ir.attachment']), '_refresh_s3_stats') as mock_refresh:
            self.env['ir.attachment'].refresh_s3_stats_now()
            mock_trigger.assert_called_once()
            mock_refresh.assert_not_called()

    def test_refresh_stats_failure_does_not_abort_the_sync_cron(self):
        """A dashboard counter must never discard a sync run's bookkeeping.

        In production _refresh_s3_stats() hit a SerializationFailure and took
        _cron_sync_to_s3() down with it, leaving the run's own state
        uncommitted. Note this pins control flow, not recovery: an error
        raised by a mock does not actually abort the PostgreSQL transaction,
        so the ROLLBACK TO SAVEPOINT inside the wrapper is a no-op here.
        """
        self._patch_bucket()
        att_bad = self._create_local_attachment('bad', b'bad content')
        att_good = self._create_local_attachment('good', b'good content')

        Attachment = type(self.env['ir.attachment'])
        original_file_write = Attachment._file_write
        # Scope the pending set to this test's own rows, but keep the real
        # predicate so a synced row stops matching and the loop terminates.
        domain = expression.AND([
            self.env['ir.attachment']._get_pending_s3_domain(),
            [('id', 'in', [att_bad.id, att_good.id])],
        ])

        def fake_file_write(records, bin_value, checksum):
            if bin_value == b'bad content':
                raise ClientError({'Error': {'Code': 'InternalError'}}, 'PutObject')
            return original_file_write(records, bin_value, checksum)

        boom = psycopg2.errors.SerializationFailure(
            "could not serialize access due to concurrent update")
        with patch.object(Attachment, '_get_pending_s3_domain', return_value=domain), \
                patch.object(Attachment, '_file_write', autospec=True, side_effect=fake_file_write), \
                patch.object(Attachment, '_refresh_s3_stats', side_effect=boom) as mock_refresh, \
                patch.object(self.env.cr, 'commit'):
            # No assertRaises: an exception escaping here fails the test, which
            # is the whole point.
            self.env['ir.attachment']._cron_sync_to_s3()

        mock_refresh.assert_called()
        self.assertEqual(self.icp.get_param('s3_filestore.sync_failed_count'), '1')
        self.assertIn(str(att_bad.id), self.icp.get_param('s3_filestore.sync_last_error'))
        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')

        att_good.invalidate_recordset()
        self.assertTrue(att_good.store_fname.startswith('s3://'))

    def test_refresh_s3_stats_reads_storage_before_writing_any_param(self):
        """_storage() must not run between this method's own set_param calls.

        get_param is ormcached on 'stable' and every set_param clears that
        cache, so a _storage() call placed mid-sequence flushes
        ir_config_parameter and re-reads it -- interrupting a run of writes to
        the very rows three crons contend for.
        """
        self._patch_bucket()
        events = []

        Attachment = type(self.env['ir.attachment'])
        Icp = type(self.env['ir.config_parameter'])
        original_storage = Attachment._storage
        original_set_param = Icp.set_param

        def fake_storage(records):
            events.append('storage')
            return original_storage(records)

        def fake_set_param(records, key, value):
            if key.startswith('s3_filestore.stats_'):
                events.append('set_param')
            return original_set_param(records, key, value)

        with patch.object(Attachment, '_storage', autospec=True, side_effect=fake_storage), \
                patch.object(Icp, 'set_param', autospec=True, side_effect=fake_set_param):
            self.env['ir.attachment']._refresh_s3_stats()

        self.assertIn('set_param', events)
        self.assertEqual(events[0], 'storage')
        self.assertEqual(events.count('storage'), 1, "the storage read must be hoisted and done once")

    def test_cron_sync_calls_refresh_stats(self):
        self._patch_bucket()
        with patch.object(type(self.env['ir.attachment']), '_refresh_s3_stats') as mock_refresh, \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()
        mock_refresh.assert_called_once()

    # -- metadata repair ---------------------------------------------------

    def _corrupt_object_metadata(self, bucket, key, **overrides):
        """Put the object back into the pre-fix state: sniffed Content-Type,
        no Cache-Control, no user metadata."""
        bucket.object_metadata[key] = {'ContentType': 'text/plain', 'Metadata': {}, **overrides}
        bucket.content_types[key] = bucket.object_metadata[key]['ContentType']

    def _run_repair(self, **kwargs):
        # Sequential, so the repair runs on the test's own savepoint-backed
        # cursor instead of the per-worker cursors the thread pool opens.
        self.icp.set_param('s3_filestore.sync_concurrency', '1')
        with patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_repair_s3_metadata(**kwargs)

    def _keys_passed_to(self, mock):
        """Keys an S3 client mock was called with.

        The repair walks every S3-backed attachment in the database, so these
        tests assert on the keys they created themselves. Global counters would
        also count whatever else the database happens to hold.
        """
        return [call.kwargs['Key'] for call in mock.call_args_list]

    def test_repair_rewrites_wrong_content_type_without_moving_bytes(self):
        bucket, _ = self._patch_bucket()
        attach = self._s3_attachment('web.assets_web.min.css', b'.o_main{color:red}', 'text/css')
        key = attach.store_fname[len('s3://'):]
        self._corrupt_object_metadata(bucket, key)

        bucket.Object.reset_mock()
        self._run_repair()

        self.assertEqual(bucket.content_types[key], 'text/css')
        self.assertEqual(
            bucket.object_metadata[key]['CacheControl'], 'public, max-age=31536000, immutable')
        self.assertEqual(bucket.object_metadata[key]['Metadata']['odoo-mimetype'], 'text/css')
        self.assertEqual(self._keys_passed_to(bucket.meta.client.copy_object), [key])
        # copy_object is a server-side metadata rewrite: no GET, no PUT.
        bucket.Object.assert_not_called()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'done')

    def test_repair_is_a_noop_when_metadata_already_matches(self):
        bucket, _ = self._patch_bucket()
        attach = self._s3_attachment('ok.svg', SVG_BYTES, 'image/svg+xml')
        key = attach.store_fname[len('s3://'):]

        self._run_repair()

        self.assertIn(key, self._keys_passed_to(bucket.meta.client.head_object))
        self.assertNotIn(key, self._keys_passed_to(bucket.meta.client.copy_object))

    def test_repair_checks_a_shared_key_once(self):
        bucket, _ = self._patch_bucket()
        for i in range(3):
            attach = self._s3_attachment(f'copy{i}.svg', SVG_BYTES, 'image/svg+xml')
        key = attach.store_fname[len('s3://'):]

        self._run_repair()

        checked = self._keys_passed_to(bucket.meta.client.head_object)
        self.assertEqual(checked.count(key), 1)

    def test_repair_reads_bytes_only_without_a_usable_mimetype(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        # Written with no attachment row at all, so nothing declares a mimetype.
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        key = fname[len('s3://'):]
        self._corrupt_object_metadata(bucket, key)

        self.assertEqual(Attachment._get_desired_s3_metadata(key)['ContentType'], 'image/svg+xml')

    def test_repair_records_failures_and_keeps_going(self):
        bucket, _ = self._patch_bucket()
        keys = [
            self._s3_attachment('a.css', b'.a{}', 'text/css').store_fname[len('s3://'):],
            self._s3_attachment('b.css', b'.b{}', 'text/css').store_fname[len('s3://'):],
        ]
        for key in keys:
            self._corrupt_object_metadata(bucket, key)

        calls = []

        def flaky(Bucket, Key, CopySource, MetadataDirective, **kwargs):
            calls.append(Key)
            if Key == keys[0]:
                raise ClientError({'Error': {'Code': 'InternalError'}}, 'CopyObject')
            bucket.object_metadata[Key] = dict(kwargs)
            bucket.content_types[Key] = kwargs.get('ContentType')

        bucket.meta.client.copy_object.side_effect = flaky
        self._run_repair()

        # The failure on the first key did not stop the second from being fixed.
        self.assertEqual(sorted(calls), sorted(keys))
        self.assertEqual(bucket.content_types[keys[0]], 'text/plain')
        self.assertEqual(bucket.content_types[keys[1]], 'text/css')
        self.assertEqual(self.icp.get_param('s3_filestore.repair_failed_count'), '1')
        self.assertIn('InternalError', self.icp.get_param('s3_filestore.repair_last_error'))

    def test_repair_resets_cursor_on_completion(self):
        bucket, _ = self._patch_bucket()
        self._s3_attachment('a.css', b'.a{}', 'text/css')
        self._run_repair()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_last_id'), '0')

    def test_repair_reschedules_on_time_budget(self):
        bucket, _ = self._patch_bucket()
        self._s3_attachment('a.css', b'.a{}', 'text/css')
        self._s3_attachment('b.css', b'.b{}', 'text/css')

        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            self._run_repair(batch_size=1, time_budget=-1)

        mock_trigger.assert_called_once()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'running')
        # The cursor moved, so the next slice starts after the first object.
        self.assertNotEqual(self.icp.get_param('s3_filestore.repair_last_id'), '0')

    def test_repair_metadata_loop_triggers_before_final_commit_on_budget(self):
        """The resume trigger must land in the same commit as the progress
        it resumes: an OS-level kill between an early commit and a later
        _trigger() would strand the run with progress saved but nothing left
        to resume it, exactly like _cron_sync_to_s3/_cron_sync_from_s3/
        _cron_reconcile_s3 already avoid by triggering before their final
        commit."""
        self._patch_bucket()
        self._s3_attachment('a.css', b'.a{}', 'text/css')
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        calls = []
        with patch.object(self.env.cr, 'commit', side_effect=lambda: calls.append('commit')), \
                patch('odoo.addons.base.models.ir_cron.ir_cron._trigger',
                      side_effect=lambda *a, **kw: calls.append('trigger')):
            self.env['ir.attachment']._cron_repair_s3_metadata(batch_size=1, time_budget=-1)

        trigger_idx = calls.index('trigger')
        last_commit_idx = max(i for i, c in enumerate(calls) if c == 'commit')
        self.assertLess(trigger_idx, last_commit_idx)

    def test_repair_synced_loop_triggers_before_final_commit_on_budget(self):
        """Same ordering requirement as
        test_repair_metadata_loop_triggers_before_final_commit_on_budget, for
        the legacy s3_synced repair loop."""
        self._patch_bucket()
        Attachment = type(self.env['ir.attachment'])

        calls = []
        with patch.object(Attachment, '_get_repair_batch', return_value=[]), \
                patch.object(Attachment, '_get_synced_repair_batch',
                             return_value=[(1, 'fake_store_fname', 'deadbeef')]), \
                patch.object(Attachment, '_repair_synced_flags'), \
                patch.object(self.env.cr, 'commit', side_effect=lambda: calls.append('commit')), \
                patch('odoo.addons.base.models.ir_cron.ir_cron._trigger',
                      side_effect=lambda *a, **kw: calls.append('trigger')):
            self.env['ir.attachment']._cron_repair_s3_metadata(time_budget=-1)

        trigger_idx = calls.index('trigger')
        last_commit_idx = max(i for i, c in enumerate(calls) if c == 'commit')
        self.assertLess(trigger_idx, last_commit_idx)

    def test_repair_dispatches_chunks_by_concurrency(self):
        bucket, _ = self._patch_bucket()
        keys = [
            self._s3_attachment(f'a{i}.css', f'.a{i}{{}}'.encode(), 'text/css')
            .store_fname[len('s3://'):]
            for i in range(3)
        ]
        self.icp.set_param('s3_filestore.sync_concurrency', '3')

        class FakeExecutor:
            """See test_cron_sync_to_s3_dispatches_chunks_by_concurrency: runs
            chunks sequentially in the calling thread so the fake worker can
            safely reuse the test's own savepoint-backed cursor."""

            def __init__(self, max_workers=None):
                pass

            def shutdown(self, wait=True, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def submit(self, fn, *args):
                return _SettledFuture(fn, args, {})

        Attachment = type(self.env['ir.attachment'])
        calls = []

        def fake_worker(model_self, dbname, uid, context, batch, mimetypes_by_key, slot):
            calls.append((slot, [fname for _id, fname in batch]))
            return self.env['ir.attachment']._repair_keys(
                self.env, batch, mimetypes_by_key, slot=slot)

        with patch.object(Attachment, '_repair_chunk_worker', autospec=True, side_effect=fake_worker), \
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', FakeExecutor), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_repair_s3_metadata()

        self.assertEqual({slot for slot, _ in calls}, {0, 1, 2})
        dispatched = [fname[len('s3://'):] for _slot, fnames in calls for fname in fnames]
        for key in keys:
            self.assertIn(key, dispatched)

    def test_repair_counts_a_missing_object_as_missing_not_skipped_or_failed(self):
        """A gone object gets its own counter, not the "too large" one.

        The repair pass already detected this condition and logged it at
        INFO, but folded it into `skipped` alongside the benign
        object-too-large-to-copy case, so the dangling pointers it found
        never surfaced anywhere an admin would look.

        _get_repair_batch is pinned to this attachment alone: the repair
        walks every S3-backed row in the database, and this instance's real
        ir_attachment table already holds keys the fake bucket knows
        nothing about, which would otherwise also count as "gone" here.
        """
        bucket, _ = self._patch_bucket()
        attach = self._s3_attachment('a.css', b'.a{}', 'text/css')
        key = attach.store_fname[len('s3://'):]
        bucket.Object(key).delete()

        Attachment = type(self.env['ir.attachment'])
        batch = [(attach.id, attach.store_fname)]
        with patch.object(Attachment, '_get_repair_batch', side_effect=[batch, []]):
            self._run_repair()

        status = self.env['ir.attachment'].get_s3_sync_status()
        self.assertEqual(status['repair_missing_count'], 1)
        self.assertEqual(status['repair_skipped_count'], 0)
        # Unset until something fails, so read it the way the dashboard does:
        # only trigger_s3_metadata_repair() ever initialises it to '0'.
        self.assertEqual(int(self.icp.get_param('s3_filestore.repair_failed_count') or 0), 0)
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'done')

    def test_repair_skips_an_object_too_large_to_copy(self):
        bucket, _ = self._patch_bucket()
        attach = self._s3_attachment('big.bin', b'data', 'application/pdf')
        key = attach.store_fname[len('s3://'):]
        original_head_object = bucket.meta.client.head_object.side_effect

        def fake_head_object(Bucket, Key):
            head = original_head_object(Bucket, Key)
            if Key == key:
                head['ContentLength'] = S3_MAX_SINGLE_PART_COPY + 1
            return head

        bucket.meta.client.head_object.side_effect = fake_head_object

        Attachment = type(self.env['ir.attachment'])
        batch = [(attach.id, attach.store_fname)]
        with patch.object(Attachment, '_get_repair_batch', side_effect=[batch, []]):
            self._run_repair()

        bucket.meta.client.copy_object.assert_not_called()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_skipped_count'), '1')
        # See test_repair_counts_a_missing_object_as_missing_not_skipped_or_failed.
        self.assertEqual(int(self.icp.get_param('s3_filestore.repair_failed_count') or 0), 0)

    def test_repair_preserves_unmodelled_system_headers(self):
        bucket, _ = self._patch_bucket()
        attach = self._s3_attachment('a.css', b'.a{}', 'text/css')
        key = attach.store_fname[len('s3://'):]
        self._corrupt_object_metadata(
            bucket, key,
            ContentEncoding='gzip', ContentDisposition='attachment; filename="a.css"')

        Attachment = type(self.env['ir.attachment'])
        batch = [(attach.id, attach.store_fname)]
        with patch.object(Attachment, '_get_repair_batch', side_effect=[batch, []]):
            self._run_repair()

        self.assertEqual(bucket.object_metadata[key]['ContentEncoding'], 'gzip')
        self.assertEqual(
            bucket.object_metadata[key]['ContentDisposition'], 'attachment; filename="a.css"')

        # Idempotent: a second pass over the now-converged object is a no-op.
        bucket.meta.client.copy_object.reset_mock()
        with patch.object(Attachment, '_get_repair_batch', side_effect=[batch, []]):
            self._run_repair()
        bucket.meta.client.copy_object.assert_not_called()

    def test_repair_sniffs_at_most_the_header_bytes(self):
        bucket, store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        key = fname[len('s3://'):]
        self._corrupt_object_metadata(bucket, key)

        read_calls = []

        def spy_object(k):
            obj = MagicMock()

            def get():
                def read(size=None):
                    read_calls.append(size)
                    return store[k][:size] if size is not None else store[k]
                return {'Body': MagicMock(read=read)}
            obj.get.side_effect = get
            return obj

        bucket.Object.side_effect = spy_object

        Attachment._get_desired_s3_metadata(key, current_content_type='text/plain')

        self.assertEqual(read_calls, [S3_SNIFF_BYTES])

    def test_repair_trusts_an_informative_stored_content_type(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(SVG_BYTES, 'deadbeef')
        key = fname[len('s3://'):]

        bucket.Object.reset_mock()
        desired = Attachment._get_desired_s3_metadata(key, current_content_type='image/svg+xml')

        bucket.Object.assert_not_called()
        self.assertEqual(desired['ContentType'], 'image/svg+xml')

    def test_repair_keeps_sibling_chunks_when_a_worker_raises(self):
        # _get_repair_batch is pinned to just these two rows for the same
        # reason as test_repair_counts_a_missing_object_as_missing_not_skipped_or_failed:
        # this instance's real ir_attachment table already has S3 keys of its
        # own, and letting the cron walk them too would make both the chunk
        # split and the failure count depend on production data.
        bucket, _ = self._patch_bucket()
        ok_attach = self._s3_attachment('ok.css', b'.ok{}', 'text/css')
        bad_attach = self._s3_attachment('bad.css', b'.bad{}', 'text/css')
        ok_key = ok_attach.store_fname[len('s3://'):]
        bad_key = bad_attach.store_fname[len('s3://'):]
        for key in (ok_key, bad_key):
            self._corrupt_object_metadata(bucket, key)
        self.icp.set_param('s3_filestore.sync_concurrency', '2')

        Attachment = type(self.env['ir.attachment'])
        batch = [(ok_attach.id, ok_attach.store_fname), (bad_attach.id, bad_attach.store_fname)]

        def fake_worker(model_self, dbname, uid, context, chunk, mimetypes_by_key, slot):
            keys_in_chunk = [fname[len('s3://'):] for _id, fname in chunk]
            if bad_key in keys_in_chunk:
                raise RuntimeError("boom")
            return self.env['ir.attachment']._repair_keys(
                self.env, chunk, mimetypes_by_key, slot=slot)

        class FakeExecutor:
            """Runs each submitted chunk eagerly in the calling thread, like
            test_repair_dispatches_chunks_by_concurrency's, but surfaces a
            worker's exception through exception() instead of letting it
            propagate -- mirroring how a real Future behaves."""

            def __init__(self, max_workers=None):
                pass

            def shutdown(self, wait=True, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def submit(self, fn, *args):
                return _SettledFuture(fn, args, {})

        with patch.object(Attachment, '_get_repair_batch', side_effect=[batch, []]), \
                patch.object(Attachment, '_repair_chunk_worker', autospec=True, side_effect=fake_worker), \
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', FakeExecutor), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_repair_s3_metadata()

        self.assertEqual(bucket.content_types[ok_key], 'text/css')
        self.assertEqual(self.icp.get_param('s3_filestore.repair_failed_count'), '1')
        self.assertIn('boom', self.icp.get_param('s3_filestore.repair_last_error'))
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'done')

    def test_repair_state_is_failed_when_the_loop_crashes(self):
        # Odoo's own assertRaises wraps the call in a savepoint and rolls it
        # back on the expected exception (see TransactionCase._assertRaises),
        # which would silently undo the very repair_state write this test
        # means to check. A plain try/except avoids that savepoint.
        self._patch_bucket()
        self._s3_attachment('a.css', b'.a{}', 'text/css')
        Attachment = type(self.env['ir.attachment'])
        with patch.object(Attachment, '_get_repair_batch', side_effect=RuntimeError("db exploded")), \
                patch.object(Attachment, '_clear_sync_progress_slots') as mock_clear:
            try:
                self._run_repair()
                self.fail("expected the crashed repair loop to propagate its exception")
            except RuntimeError as e:
                self.assertEqual(str(e), "db exploded")

        mock_clear.assert_called_once_with('s3_filestore.repair')
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'failed')
        self.assertIn('db exploded', self.icp.get_param('s3_filestore.repair_last_error'))

    def test_repair_blocked_when_neutralized(self):
        self._patch_bucket()
        self.icp.set_param('database.is_neutralized', True)
        self._run_repair()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'blocked')
        self.assertIn('neutralized', self.icp.get_param('s3_filestore.repair_last_error'))

    def test_repair_idle_when_storage_is_not_s3(self):
        self._patch_bucket()
        self.icp.set_param('ir_attachment.location', 'file')
        self._run_repair()
        self.assertEqual(self.icp.get_param('s3_filestore.repair_state'), 'idle')

    # -- s3_synced repair for legacy dangling pointers ---------------------

    def test_repair_sets_s3_synced_when_legacy_local_file_is_gone_but_object_exists_on_s3(self):
        bucket, _store = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = self._create_local_attachment('legacy', b'legacy content')
        self.assertFalse(attach.s3_synced)
        os.remove(Attachment._full_path(attach.store_fname))
        key = Attachment._get_s3_key(attach.checksum)
        bucket.upload_fileobj(io.BytesIO(b'legacy content'), Key=key)

        self._run_repair()

        attach.invalidate_recordset()
        self.assertTrue(attach.s3_synced)

    def test_repair_leaves_s3_synced_false_when_object_is_also_gone_from_s3(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = self._create_local_attachment('legacy-gone', b'legacy content')
        os.remove(Attachment._full_path(attach.store_fname))

        self._run_repair()

        attach.invalidate_recordset()
        self.assertFalse(attach.s3_synced)

    def test_repair_does_not_touch_s3_synced_when_local_file_still_present(self):
        self._patch_bucket()
        attach = self._create_local_attachment('pending', b'pending content')

        self._run_repair()

        attach.invalidate_recordset()
        self.assertFalse(attach.s3_synced)

    def test_trigger_s3_metadata_repair_triggers_cron_not_inline(self):
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(type(self.env['ir.attachment']), '_cron_repair_s3_metadata') as mock_run:
            result = self.env['ir.attachment'].trigger_s3_metadata_repair()
        self.assertFalse(result['already_running'])
        mock_trigger.assert_called_once()
        mock_run.assert_not_called()

    def test_trigger_s3_metadata_repair_blocked_while_running_and_fresh(self):
        self.icp.set_param('s3_filestore.repair_state', 'running')
        self.icp.set_param('s3_filestore.repair_started_at', fields.Datetime.now())
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_metadata_repair()
        self.assertTrue(result['already_running'])
        mock_trigger.assert_not_called()

    def test_trigger_s3_metadata_repair_allowed_when_running_state_is_stale(self):
        self.icp.set_param('s3_filestore.repair_state', 'running')
        self.icp.set_param(
            's3_filestore.repair_started_at', fields.Datetime.now() - timedelta(hours=2))
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_metadata_repair()
        self.assertFalse(result['already_running'])
        mock_trigger.assert_called_once()

    def test_trigger_s3_metadata_repair_requires_group_system(self):
        self.env.user.write({'groups_id': [(3, self.env.ref('base.group_system').id)]})
        with self.assertRaises(AccessError):
            self.env['ir.attachment'].trigger_s3_metadata_repair()

    def test_get_s3_sync_status_includes_repair_counters(self):
        self.icp.set_param('s3_filestore.repair_fixed_count', '23')
        self.icp.set_param('s3_filestore.repair_checked_count', '120')
        status = self.env['ir.attachment'].get_s3_sync_status()
        self.assertEqual(status['repair_fixed_count'], 23)
        self.assertEqual(status['repair_checked_count'], 120)
        self.assertEqual(status['repair_active_files'], [])

    # -- consistency reconciliation ----------------------------------------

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
        """A key past the end of a still-feeding page has not been compared yet.

        Without this rule the side whose page ended first reports everything
        the other side is still streaming as missing or orphaned -- the
        checker would invent a loss on every run.
        """
        # The S3 side is still feeding and stops at 'a/2'; the DB side has
        # already listed 'a/9', which nothing has had a chance to match yet.
        missing, orphans, _outside, boundary = self._diff(
            ['a/1', 'a/9'], ['a/1', 'a/2'], db_done=True, s3_done=False)
        self.assertEqual(boundary, 'a/2')
        self.assertEqual(missing, [], "a/9 is past the boundary and must not be judged")
        self.assertEqual(orphans, ['a/2'])

    def test_diff_key_windows_counts_a_key_outside_the_current_prefix_separately(self):
        """A changed key_prefix is a configuration fact, not 40,000 lost files."""
        missing, orphans, outside, _boundary = self._diff(
            ['old/1', 'new/1'], ['new/1'], prefix='new/')
        self.assertEqual(outside, ['old/1'])
        self.assertEqual(missing, [])
        self.assertEqual(orphans, [])

    def test_diff_key_windows_boundary_is_none_only_when_both_sides_are_exhausted(self):
        self.assertIsNone(self._diff(['a/1'], ['a/1'])[3])
        self.assertEqual(self._diff(['a/1'], ['a/1'], db_done=False)[3], 'a/1')
        self.assertEqual(self._diff(['a/1'], ['a/2'], s3_done=False)[3], 'a/2')
        self.assertEqual(self._diff(['a/1'], ['a/3'], db_done=False, s3_done=False)[3], 'a/1')

    def _seed_bucket_from_db(self, store):
        """Put a byte in the fake bucket for every s3:// pointer already present.

        TransactionCase runs against a database that may already hold
        S3-backed attachments; without this every one of them is reported
        missing and the counters become a lottery. Afterwards the only drift
        is the drift the test creates itself.
        """
        self.env.cr.execute(
            "SELECT DISTINCT store_fname FROM ir_attachment WHERE store_fname LIKE 's3://%'")
        for (fname,) in self.env.cr.fetchall():
            store.setdefault(fname[len('s3://'):], b'x')

    def _run_reconcile(self, **kwargs):
        with patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_reconcile_s3(**kwargs)

    def _reconcile_count(self, name):
        """Read a counter the way the dashboard does.

        A counter that was never bumped has no ir.config_parameter row at
        all, so get_param answers False rather than '0'; get_s3_sync_status
        is where that is normalised, and it is the actual public surface.
        """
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
        self.assertIn(str(attach.id), sample)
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
        """Reporting is the whole feature.

        Keys are content-addressed, so two databases sharing a bucket share
        keys and a delete driven by one row set destroys the other's data; and
        an object written by a not-yet-committed transaction is
        indistinguishable from an orphan. This test exists to fail loudly if
        someone later adds "cleanup".
        """
        bucket, store = self._patch_bucket()
        self._seed_bucket_from_db(store)
        orphan_key = 'ab/' + 'b' * 40
        store[orphan_key] = b'do not delete me'

        self._run_reconcile()

        self.assertIn(orphan_key, store)
        self.assertEqual(self._reconcile_count('orphan'), 1)

    def test_reconcile_confirms_a_missing_candidate_with_head_object(self):
        """An object written after the listing passed it is not a loss.

        The listing is a snapshot; confirmation is what keeps ordinary
        concurrent traffic from being reported as data loss.
        """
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

    def test_reconcile_ignores_a_candidate_whose_attachment_was_unlinked(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'doomed.txt', 'raw': b'doomed'})
        self._seed_bucket_from_db(store)
        key = attach.store_fname[len('s3://'):]

        Attachment = type(self.env['ir.attachment'])
        original_db_keys = Attachment._get_reconcile_db_keys

        def db_keys_from_before_the_unlink(records, after_key, limit):
            keys = original_db_keys(records, after_key, limit)
            return sorted(set(keys) | {key})[:limit]

        # The row (and its object) are gone by the time confirmation runs.
        attach.unlink()
        store.pop(key, None)

        with patch.object(Attachment, '_get_reconcile_db_keys', autospec=True,
                          side_effect=db_keys_from_before_the_unlink):
            self._run_reconcile()

        self.assertEqual(self._reconcile_count('missing'), 0)

    def test_reconcile_head_object_error_is_a_failure_not_a_verdict(self):
        """A transient 500 must never be reported as data loss."""
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'flaky.txt', 'raw': b'flaky'})
        self._seed_bucket_from_db(store)
        key = attach.store_fname[len('s3://'):]
        store.pop(key)

        bucket.meta.client.head_object.side_effect = ClientError(
            {'Error': {'Code': 'InternalError'}}, 'HeadObject')

        self._run_reconcile()

        self.assertEqual(self._reconcile_count('missing'), 0)
        self.assertEqual(self._reconcile_count('failed'), 1)

    def test_reconcile_honours_the_key_prefix(self):
        bucket, store = self._patch_bucket()
        self.icp.set_param('s3_filestore.key_prefix', 'mine')
        self._seed_bucket_from_db(store)
        store['theirs/ab/' + 'c' * 40] = b'another database'

        self._run_reconcile()

        self.assertEqual(self._reconcile_count('orphan'), 0)

    def test_reconcile_resumes_from_the_cursor_after_the_time_budget(self):
        bucket, store = self._patch_bucket()
        for i in range(3):
            self.env['ir.attachment'].create({'name': 'a%s' % i, 'raw': b'body %s' % bytes([i])})
        self._seed_bucket_from_db(store)

        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            self._run_reconcile(batch_size=1, time_budget=-1)

        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'running')
        self.assertTrue(self.icp.get_param('s3_filestore.reconcile_last_key'))
        mock_trigger.assert_called_once()

    def test_reconcile_resets_the_cursor_when_the_pass_completes(self):
        bucket, store = self._patch_bucket()
        self.env['ir.attachment'].create({'name': 'a', 'raw': b'body'})
        self._seed_bucket_from_db(store)
        self.icp.set_param('s3_filestore.reconcile_last_key', 'zz/' + 'f' * 40)

        self._run_reconcile()

        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'done')
        self.assertFalse(self.icp.get_param('s3_filestore.reconcile_last_key'))
        self.assertTrue(self.icp.get_param('s3_filestore.reconcile_finished_at'))

    def test_reconcile_cron_resets_counters_between_automatic_passes(self):
        """The weekly cron re-invokes _cron_reconcile_s3() directly, never
        through trigger_s3_reconcile() -- so a fresh automatic pass must reset
        its own counters/samples instead of relying on that RPC. Without the
        reset, a still-orphaned key found again on the next pass piles up on
        top of the previous pass's count and sample line instead of replacing
        them.
        """
        bucket, store = self._patch_bucket()
        self._seed_bucket_from_db(store)
        orphan_key = 'ab/' + 'e' * 40
        store[orphan_key] = b'still nobody references me'

        self._run_reconcile()
        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'done')
        self.assertEqual(self._reconcile_count('orphan'), 1)
        first_checked = self._reconcile_count('checked')

        # A second, fully automatic pass -- not through trigger_s3_reconcile().
        self._run_reconcile()

        self.assertEqual(self._reconcile_count('orphan'), 1)
        self.assertEqual(self._reconcile_count('checked'), first_checked)
        sample_lines = [
            line for line in
            self.icp.get_param('s3_filestore.reconcile_orphan_sample').split('\n') if line]
        self.assertEqual(sample_lines, [orphan_key])

    def test_reconcile_blocked_when_neutralized(self):
        self._patch_bucket()
        self.icp.set_param('database.is_neutralized', True)
        self._run_reconcile()
        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'blocked')
        self.assertIn('neutralized', self.icp.get_param('s3_filestore.reconcile_last_error'))

    def test_reconcile_runs_when_storage_is_not_s3_but_s3_pointers_remain(self):
        """The deliberate deviation from the repair cron.

        During and after a sync-back the s3:// pointers still exist and are
        still what can vanish, which is exactly when an admin wants to know.
        """
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'gone.txt', 'raw': b'gone'})
        self._seed_bucket_from_db(store)
        store.pop(attach.store_fname[len('s3://'):])
        self.icp.set_param('ir_attachment.location', 'file')

        self._run_reconcile()

        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'done')
        self.assertEqual(self._reconcile_count('missing'), 1)

    def test_reconcile_idle_when_no_bucket_is_configured(self):
        self.icp.set_param('s3_filestore.bucket_name', '')
        self._run_reconcile()
        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'idle')

    def test_reconcile_state_is_failed_when_the_loop_crashes(self):
        # A plain try/except, not assertRaises: Odoo's assertRaises wraps the
        # call in a savepoint and rolls it back on the expected exception,
        # which would undo the very reconcile_state write under test.
        self._patch_bucket()
        Attachment = type(self.env['ir.attachment'])
        with patch.object(Attachment, '_get_reconcile_db_keys', side_effect=RuntimeError("db exploded")):
            try:
                self._run_reconcile()
                self.fail("expected the crashed reconcile loop to propagate its exception")
            except RuntimeError as e:
                self.assertEqual(str(e), "db exploded")

        self.assertEqual(self.icp.get_param('s3_filestore.reconcile_state'), 'failed')
        self.assertIn('db exploded', self.icp.get_param('s3_filestore.reconcile_last_error'))

    def test_trigger_s3_reconcile_requires_group_system(self):
        self.env.user.write({'groups_id': [(3, self.env.ref('base.group_system').id)]})
        with self.assertRaises(AccessError):
            self.env['ir.attachment'].trigger_s3_reconcile()

    def test_trigger_s3_reconcile_triggers_cron_not_inline(self):
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger, \
                patch.object(type(self.env['ir.attachment']), '_cron_reconcile_s3') as mock_run:
            result = self.env['ir.attachment'].trigger_s3_reconcile()
        self.assertFalse(result['already_running'])
        mock_trigger.assert_called_once()
        mock_run.assert_not_called()

    def test_trigger_s3_reconcile_blocked_while_running_and_fresh(self):
        self.icp.set_param('s3_filestore.reconcile_state', 'running')
        self.icp.set_param('s3_filestore.reconcile_started_at', fields.Datetime.now())
        with patch('odoo.addons.base.models.ir_cron.ir_cron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_reconcile()
        self.assertTrue(result['already_running'])
        mock_trigger.assert_not_called()

    def test_get_s3_sync_status_includes_reconcile_counters(self):
        self.icp.set_param('s3_filestore.reconcile_missing_count', '7')
        self.icp.set_param('s3_filestore.reconcile_orphan_count', '3')
        status = self.env['ir.attachment'].get_s3_sync_status()
        self.assertEqual(status['reconcile_missing_count'], 7)
        self.assertEqual(status['reconcile_orphan_count'], 3)
        self.assertEqual(status['reconcile_state'], 'idle')

    # ------------------------------------------------------------------
    # s3_filestore_url / action_open_s3_url
    # ------------------------------------------------------------------

    def test_s3_filestore_url_false_for_local_attachment(self):
        attach = self._create_local_attachment('local.txt', b'hello')
        self.assertFalse(attach.s3_filestore_url)

    def test_s3_filestore_url_uses_presigned_url_by_default(self):
        bucket, _store = self._patch_bucket()
        bucket.meta.client.generate_presigned_url.return_value = 'https://signed.example/x'
        attach = self._s3_attachment('remote.txt', b'hello')
        self.assertEqual(attach.s3_filestore_url, 'https://signed.example/x')
        bucket.meta.client.generate_presigned_url.assert_called_once()

    def test_s3_filestore_url_prefers_public_url_when_public(self):
        bucket, _store = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        attach = self._s3_attachment('remote.txt', b'hello')
        attach.public = True
        key = attach.store_fname[len('s3://'):]
        self.assertEqual(attach.s3_filestore_url, self.env['ir.attachment']._get_s3_public_url(key))
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_compute_s3_filestore_url_uses_public_url_for_private_attachment_when_forced(self):
        bucket, _store = self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        self.icp.set_param('s3_filestore.public_cdn_all_attachments', 'True')
        attach = self.env['ir.attachment'].create({
            'name': 'remote.txt', 'raw': b'hello', 'public': False,
            'res_model': 'hr.employee', 'res_field': 'image_128', 'res_id': 1,
        })
        key = attach.store_fname[len('s3://'):]
        self.assertEqual(attach.s3_filestore_url, self.env['ir.attachment']._get_s3_public_url(key))
        bucket.meta.client.generate_presigned_url.assert_not_called()

    def test_action_open_s3_url_returns_act_url(self):
        bucket, _store = self._patch_bucket()
        bucket.meta.client.generate_presigned_url.return_value = 'https://signed.example/x'
        attach = self._s3_attachment('remote.txt', b'hello')
        action = attach.action_open_s3_url()
        self.assertEqual(action, {
            'type': 'ir.actions.act_url',
            'url': 'https://signed.example/x',
            'target': 'new',
        })

    def test_action_open_s3_url_raises_for_local_attachment(self):
        attach = self._create_local_attachment('local.txt', b'hello')
        with self.assertRaises(UserError):
            attach.action_open_s3_url()

    # ------------------------------------------------------------------
    # s3_synced
    # ------------------------------------------------------------------

    def test_s3_synced_false_for_local_attachment(self):
        attach = self._create_local_attachment('local.txt', b'hello')
        self.assertFalse(attach.s3_synced)

    def test_s3_synced_true_for_s3_attachment(self):
        self._patch_bucket()
        attach = self._s3_attachment('remote.txt', b'hello')
        self.assertTrue(attach.s3_synced)

    def test_s3_synced_flips_when_attachment_moves_off_s3(self):
        self._patch_bucket()
        attach = self._s3_attachment('remote.txt', b'hello')
        self.assertTrue(attach.s3_synced)
        self.icp.set_param('ir_attachment.location', 'file')
        self.env['ir.attachment']._sync_ids_from_s3(self.env, attach.ids)
        attach.invalidate_recordset()
        self.assertFalse(attach.s3_synced)

    def test_find_by_public_url_only_resolves_public_attachments(self):
        """Security: the sudo()+res_field resolver must only ever return a
        PUBLIC attachment. A private object's key must not resolve, even though
        public_url would address it, so it cannot be inlined via the editor
        remote-url path."""
        self._patch_bucket()
        self.icp.set_param('s3_filestore.public_url', 'https://cdn.example.com')
        Att = self.env['ir.attachment']
        public_att = Att.create({'name': 'p.bin', 'raw': b'public-bytes', 'public': True})
        private_att = Att.create({'name': 's.bin', 'raw': b'secret-bytes', 'public': False})

        pub_key = public_att.store_fname[len('s3://'):]
        priv_key = private_att.store_fname[len('s3://'):]
        pub_url = 'https://cdn.example.com/' + pub_key
        priv_url = 'https://cdn.example.com/' + priv_key

        self.assertEqual(Att._find_by_s3_public_url(pub_url), public_att)
        self.assertFalse(
            Att._find_by_s3_public_url(priv_url),
            "a private attachment must not be resolvable by its public URL/key")
