from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    chunk_upload_size_mb = fields.Integer(
        string='Chunk Size (MB)',
        default=90,
        config_parameter='chunk_upload.chunk_size_mb',
        help='Max size of each chunk POSTed to the server. Keep below your '
             'reverse-proxy limit (Cloudflare: 100 MB). Default: 90 MB.',
    )
    chunk_upload_import_batch_size = fields.Integer(
        string='Import Batch Size (rows)',
        default=2000,
        config_parameter='chunk_upload.import_batch_size',
        help='Rows per batch during import. Lower = less memory. '
             '0 = use client value.',
    )
    chunk_upload_csv_encoding_sample_kb = fields.Integer(
        string='CSV Encoding Detection Sample (KB)',
        default=128,
        config_parameter='chunk_upload.csv_encoding_sample_kb',
        help='KB fed to chardet for encoding detection. 128 is enough for all '
             'normal files.',
    )
    chunk_upload_csv_separator_sample_kb = fields.Integer(
        string='CSV Separator Detection Sample (KB)',
        default=1024,
        config_parameter='chunk_upload.csv_separator_sample_kb',
        help='KB decoded to detect the CSV column separator.',
    )
