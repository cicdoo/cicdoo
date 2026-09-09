import logging

import psycopg2
from werkzeug.exceptions import NotFound

from odoo import api, models
from odoo.exceptions import UserError
from odoo.http import Stream

_logger = logging.getLogger(__name__)

try:
    import boto3
    from botocore.exceptions import ClientError
except ImportError:
    boto3 = None
    ClientError = Exception
    _logger.warning("boto3 is not installed, S3 filestore storage will not be available")

S3_MARKER = 's3://'


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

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
        resource = session.resource('s3', endpoint_url=endpoint_url or None)
        return resource.Bucket(bucket_name)

    @api.model
    def _get_s3_key_prefix(self):
        prefix = self.env['ir.config_parameter'].sudo().get_param('s3_filestore.key_prefix')
        return prefix.strip('/') + '/' if prefix else ''

    @api.model
    def _get_storage_domain(self):
        if self._storage() == 's3':
            return [
                '|',
                ('db_datas', '!=', False),
                '&', ('store_fname', '!=', False), ('store_fname', 'not like', 's3://%'),
            ]
        return super()._get_storage_domain()

    @api.model
    def _file_read(self, fname):
        if not fname.startswith(S3_MARKER):
            return super()._file_read(fname)

        assert isinstance(self, IrAttachment)
        key = fname[len(S3_MARKER):]
        bucket = self._get_s3_bucket()
        try:
            return bucket.Object(key).get()['Body'].read()
        except ClientError:
            _logger.info("_file_read reading s3 key %s", key, exc_info=True)
        return b''

    @api.model
    def _file_write(self, bin_value, checksum):
        if self._storage() != 's3':
            return super()._file_write(bin_value, checksum)

        assert isinstance(self, IrAttachment)
        key = self._get_s3_key_prefix() + checksum[:2] + '/' + checksum
        bucket = self._get_s3_bucket()
        bucket.Object(key).put(Body=bin_value)
        return S3_MARKER + key

    @api.model
    def _file_delete(self, fname):
        if not fname.startswith(S3_MARKER):
            return super()._file_delete(fname)

        assert isinstance(self, IrAttachment)
        key = fname[len(S3_MARKER):]
        self._cr.execute("SELECT COUNT(*) FROM ir_attachment WHERE store_fname = %s", [fname])
        if self._cr.fetchone()[0] == 0:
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
        cr = self._cr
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

        key = self.store_fname[len(S3_MARKER):]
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
