from urllib.parse import urlsplit

from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    ir_attachment_location = fields.Selection(
        [('file', 'File System'), ('db', 'Database'), ('s3', 'Amazon S3')],
        string="Attachments Storage",
        config_parameter='ir_attachment.location',
        default='file',
        groups='base.group_system',
    )
    s3_filestore_bucket_name = fields.Char(
        string="Bucket Name", config_parameter='s3_filestore.bucket_name', groups='base.group_system')
    s3_filestore_region = fields.Char(
        string="Region", config_parameter='s3_filestore.region', groups='base.group_system')
    s3_filestore_endpoint_url = fields.Char(
        string="Endpoint URL", config_parameter='s3_filestore.endpoint_url', groups='base.group_system')
    s3_filestore_key_prefix = fields.Char(
        string="Key Prefix", config_parameter='s3_filestore.key_prefix', groups='base.group_system')
    s3_filestore_public_url = fields.Char(
        string="Public URL / CDN Base URL", config_parameter='s3_filestore.public_url', groups='base.group_system')
    s3_filestore_access_key_id = fields.Char(
        string="Access Key ID", config_parameter='s3_filestore.access_key_id', groups='base.group_system')
    s3_filestore_secret_access_key = fields.Char(
        string="Secret Access Key", config_parameter='s3_filestore.secret_access_key', groups='base.group_system')
    s3_filestore_sync_concurrency = fields.Integer(
        string="Sync Concurrency", config_parameter='s3_filestore.sync_concurrency',
        default=4, groups='base.group_system')

    @api.onchange('s3_filestore_public_url')
    def _onchange_s3_filestore_public_url(self):
        """Give a bare hostname the scheme its two consumers both require.

        A value like ``cdn.example.com`` looks right in the form and is wrong
        everywhere it is used: the redirect it builds is relative (so the
        browser resolves it against the Odoo host) and the reverse lookup that
        matches on (scheme, netloc) never fires. ir.attachment normalises on
        read too -- this just means the admin sees what was actually stored.
        """
        for record in self:
            base = (record.s3_filestore_public_url or '').strip().rstrip('/')
            if base and not urlsplit(base).scheme:
                base = 'https://' + base.lstrip('/')
            record.s3_filestore_public_url = base or False
