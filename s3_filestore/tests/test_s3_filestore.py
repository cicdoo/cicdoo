from unittest.mock import MagicMock, patch

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class TestS3Filestore(TransactionCase):

    def setUp(self):
        super().setUp()
        self.icp = self.env['ir.config_parameter'].sudo()
        self.icp.set_param('ir_attachment.location', 's3')
        self.icp.set_param('s3_filestore.bucket_name', 'test-bucket')
        self.addCleanup(self.icp.set_param, 'ir_attachment.location', 'file')

    def _patch_bucket(self):
        store = {}

        def fake_object(key):
            obj = MagicMock()
            obj.put.side_effect = lambda Body: store.__setitem__(key, Body)
            obj.get.side_effect = lambda: {'Body': MagicMock(read=lambda: store[key])}
            obj.delete.side_effect = lambda: store.pop(key, None)
            return obj

        bucket = MagicMock()
        bucket.name = 'test-bucket'
        bucket.Object.side_effect = fake_object

        patcher = patch.object(type(self.env['ir.attachment']), '_get_s3_bucket', return_value=bucket)
        patcher.start()
        self.addCleanup(patcher.stop)
        return bucket, store

    def test_get_storage_domain_s3(self):
        domain = self.env['ir.attachment']._get_storage_domain()
        self.assertIn(('db_datas', '!=', False), domain)

    def test_file_write_read_roundtrip(self):
        self._patch_bucket()
        Attachment = self.env['ir.attachment']
        fname = Attachment._file_write(b'hello world', 'deadbeef')
        self.assertTrue(fname.startswith('s3://'))
        self.assertEqual(Attachment._file_read(fname), b'hello world')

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
