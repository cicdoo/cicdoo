from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    chunk_upload_size_mb = fields.Integer(
        string='Chunk Size (MB)',
        default=30,
        config_parameter='chunk_upload.chunk_size_mb',
        help='Maximum size in megabytes of each individual chunk sent to the server. '
             'Must be smaller than your reverse-proxy upload limit (e.g. Cloudflare: 100 MB). '
             'Default: 90 MB.',
    )
