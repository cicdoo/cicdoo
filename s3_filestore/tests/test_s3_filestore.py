from datetime import timedelta
from unittest.mock import MagicMock, patch

from botocore.exceptions import ClientError

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.http import STATIC_CACHE_LONG
from odoo.tests.common import TransactionCase
from odoo.tools import config, human_size


class TestS3Filestore(TransactionCase):

    def setUp(self):
        super().setUp()
        self.icp = self.env['ir.config_parameter'].sudo()
        self.icp.set_param('ir_attachment.location', 's3')
        self.icp.set_param('s3_filestore.bucket_name', 'test-bucket')
        # This instance may itself be neutralized; tests must control this
        # parameter explicitly rather than inherit whatever the live DB has.
        self.icp.set_param('database.is_neutralized', False)
        self.addCleanup(self.icp.set_param, 'ir_attachment.location', 'file')

    def _patch_bucket(self):
        store = {}
        content_types = {}

        def fake_object(key):
            obj = MagicMock()
            obj.put.side_effect = lambda Body, ContentType=None: (
                store.__setitem__(key, Body),
                content_types.__setitem__(key, ContentType),
            )
            obj.get.side_effect = lambda: {
                'Body': MagicMock(read=lambda size=None: store[key][:size] if size is not None else store[key]),
            }
            obj.delete.side_effect = lambda: store.pop(key, None)
            return obj

        bucket = MagicMock()
        bucket.name = 'test-bucket'
        bucket.Object.side_effect = fake_object
        bucket.content_types = content_types

        patcher = patch.object(type(self.env['ir.attachment']), '_get_s3_bucket', return_value=bucket)
        patcher.start()
        self.addCleanup(patcher.stop)
        return bucket, store

    def test_get_storage_domain_s3(self):
        domain = self.env['ir.attachment']._get_storage_domain()
        self.assertIn(('db_datas', '!=', False), domain)
        self.assertIn(('file_size', '>', 0), domain)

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

    def test_file_read_raises_on_client_error(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'hello world', 'deadbeef')
        bucket.Object.side_effect = None
        bucket.Object.return_value.get.side_effect = ClientError(
            {'Error': {'Code': 'InternalError'}}, 'GetObject')
        with self.assertRaises(ClientError):
            Attachment._file_read(fname)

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
        self.assertIn(key, store)

        att2.unlink()
        self.assertNotIn(key, store)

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

    def _create_local_attachment(self, name, content):
        self.icp.set_param('ir_attachment.location', 'file')
        attach = self.env['ir.attachment'].create({'name': name, 'raw': content})
        self.icp.set_param('ir_attachment.location', 's3')
        return attach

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
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger, \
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
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_sync()
        self.assertEqual(result, {'already_running': True})
        mock_trigger.assert_not_called()

    def test_trigger_s3_sync_allowed_when_running_state_is_stale(self):
        self.icp.set_param('s3_filestore.sync_state', 'running')
        stale_started_at = fields.Datetime.now() - timedelta(
            seconds=self.env['ir.attachment']._get_sync_stale_timeout() + 60)
        self.icp.set_param('s3_filestore.sync_started_at', fields.Datetime.to_string(stale_started_at))
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger:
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
        self.assertEqual(stream.max_age, STATIC_CACHE_LONG)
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

    def test_to_http_stream_public_attachment_falls_back_to_presigned_without_public_url(self):
        bucket, _ = self._patch_bucket()
        Attachment = self.env['ir.attachment']
        attach = Attachment.create({
            'name': 'public.png', 'raw': b'fake png', 'mimetype': 'image/png', 'public': True,
        })
        stream = attach._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertEqual(stream.max_age, 300)
        bucket.meta.client.generate_presigned_url.assert_called_once()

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
            {'ETag', 'Content-Length', 'Content-Range', 'Accept-Ranges'},
        )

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

        class FakeExecutor:
            def __init__(self, max_workers=None):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def map(self, fn, iterable):
                return [fn(x) for x in iterable]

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
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', FakeExecutor), \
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
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger, \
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
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger:
            result = self.env['ir.attachment'].trigger_s3_sync_back()
        self.assertEqual(result, {'already_running': True})
        mock_trigger.assert_not_called()

    def test_trigger_s3_sync_back_allowed_when_running_state_is_stale(self):
        self.icp.set_param('ir_attachment.location', 'file')
        self.icp.set_param('s3_filestore.sync_back_state', 'running')
        stale_started_at = fields.Datetime.now() - timedelta(
            seconds=self.env['ir.attachment']._get_sync_stale_timeout() + 60)
        self.icp.set_param('s3_filestore.sync_back_started_at', fields.Datetime.to_string(stale_started_at))
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger:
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
            failures = self.env['ir.attachment']._sync_ids_to_s3(self.env, [att_bad.id, att_good.id])

        self.assertEqual([f[0] for f in failures], [att_bad.id])
        self.assertIn('boom', failures[0][1])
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
            failures = self.env['ir.attachment']._sync_ids_from_s3(self.env, [att_bad.id, att_good.id])

        self.assertEqual([f[0] for f in failures], [att_bad.id])
        self.assertIn('boom', failures[0][1])
        att_good.invalidate_recordset()
        self.assertFalse(att_good.store_fname.startswith('s3://'))

    def test_sync_ids_from_s3_registers_failure_on_client_error_instead_of_blanking(self):
        bucket, store = self._patch_bucket()
        attach = self.env['ir.attachment'].create({'name': 'flaky', 'raw': b'flaky content'})
        self.icp.set_param('ir_attachment.location', 'file')
        original_store_fname = attach.store_fname

        bucket.Object.side_effect = None
        bucket.Object.return_value.get.side_effect = ClientError(
            {'Error': {'Code': 'InternalError'}}, 'GetObject')

        failures = self.env['ir.attachment']._sync_ids_from_s3(self.env, [attach.id])

        self.assertEqual([f[0] for f in failures], [attach.id])
        attach.invalidate_recordset()
        self.assertEqual(attach.store_fname, original_store_fname)

    def test_cron_sync_to_s3_dispatches_chunks_by_concurrency(self):
        self._patch_bucket()
        atts = [self._create_local_attachment('a%s' % i, ('content %s' % i).encode()) for i in range(7)]
        self.icp.set_param('s3_filestore.sync_concurrency', '3')

        calls = []
        executor_calls = []

        class FakeExecutor:
            """Runs chunks sequentially in the calling thread instead of real
            threads, so the fake worker below can safely reuse the test's
            single savepoint-backed cursor."""

            def __init__(self, max_workers=None):
                executor_calls.append(max_workers)

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def map(self, fn, iterable):
                return [fn(x) for x in iterable]

        Attachment = type(self.env['ir.attachment'])

        def fake_worker(model_self, dbname, uid, context, ids, slot):
            calls.append((slot, list(ids)))
            return self.env['ir.attachment']._sync_ids_to_s3(self.env, ids)

        with patch.object(Attachment, '_sync_chunk_to_s3_worker', autospec=True, side_effect=fake_worker), \
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', FakeExecutor), \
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
        self._create_local_attachment('a1', b'content one')
        self._create_local_attachment('a2', b'content two')
        self._create_local_attachment('a3', b'content three')
        self.icp.set_param('s3_filestore.sync_concurrency', '3')

        class FakeExecutor:
            """See test_cron_sync_to_s3_dispatches_chunks_by_concurrency: runs
            chunks sequentially in the calling thread so the fake worker can
            safely reuse the test's own savepoint-backed cursor."""

            def __init__(self, max_workers=None):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def map(self, fn, iterable):
                return [fn(x) for x in iterable]

        Attachment = type(self.env['ir.attachment'])
        calls = []

        def fake_worker(model_self, dbname, uid, context, ids, slot):
            def on_progress(attach):
                self.env['ir.attachment']._report_sync_progress('s3_filestore.sync', slot, attach)
                calls.append((slot, attach.id, attach.name))
            return self.env['ir.attachment']._sync_ids_to_s3(self.env, ids, on_progress=on_progress)

        with patch.object(Attachment, '_sync_chunk_to_s3_worker', autospec=True, side_effect=fake_worker), \
                patch('odoo.addons.s3_filestore.models.ir_attachment.ThreadPoolExecutor', FakeExecutor), \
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
        self._create_local_attachment('a1', b'content one')
        self._create_local_attachment('a2', b'content two')
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        calls = []

        def fake_report(model_self, prefix, slot, attach):
            calls.append((prefix, slot, attach.name))

        with patch.object(type(self.env['ir.attachment']), '_report_sync_progress',
                          autospec=True, side_effect=fake_report), \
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
                patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger, \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3(batch_size=1, cpu_budget=0.5)

        mock_trigger.assert_called_once()
        for att in atts:
            att.invalidate_recordset()
        synced = sum(1 for a in atts if a.store_fname and a.store_fname.startswith('s3://'))
        self.assertEqual(synced, 1)

    def test_cron_sync_to_s3_stops_on_non_convergent_rows(self):
        self._patch_bucket()
        att = self._create_local_attachment('stuck', b'stuck content')
        self.icp.set_param('s3_filestore.sync_concurrency', '1')

        Attachment = type(self.env['ir.attachment'])
        with patch.object(Attachment, '_sync_ids_to_s3', return_value=[]), \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3(batch_size=100)

        self.assertEqual(self.icp.get_param('s3_filestore.sync_state'), 'done')
        self.assertIn(str(att.id), self.icp.get_param('s3_filestore.sync_last_error', ''))
        self.assertGreaterEqual(int(self.icp.get_param('s3_filestore.sync_failed_count', '0')), 1)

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
                patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger, \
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
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger:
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
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger:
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
        with patch('odoo.addons.base.models.ir_cron.IrCron._trigger') as mock_trigger, \
                patch.object(type(self.env['ir.attachment']), '_refresh_s3_stats') as mock_refresh:
            self.env['ir.attachment'].refresh_s3_stats_now()
            mock_trigger.assert_called_once()
            mock_refresh.assert_not_called()

    def test_cron_sync_calls_refresh_stats(self):
        self._patch_bucket()
        with patch.object(type(self.env['ir.attachment']), '_refresh_s3_stats') as mock_refresh, \
                patch.object(self.env.cr, 'commit'):
            self.env['ir.attachment']._cron_sync_to_s3()
        mock_refresh.assert_called_once()
