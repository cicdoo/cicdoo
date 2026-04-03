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
    chunk_upload_import_batch_size = fields.Integer(
        string='Import Batch Size (rows)',
        default=2000,
        config_parameter='chunk_upload.import_batch_size',
        help='Number of rows processed per batch during file import. '
             'Smaller values use less memory; larger values are faster but may time out. '
             'Set to 0 to use the client-supplied value (default: 2000).',
    )
    chunk_upload_csv_encoding_sample_kb = fields.Integer(
        string='CSV Encoding Detection Sample (KB)',
        default=128,
        config_parameter='chunk_upload.csv_encoding_sample_kb',
        help='How many kilobytes of a CSV file to feed to chardet for encoding detection. '
             '128 KB is sufficient for virtually all files. Raise only if encoding is '
             'misdetected on unusual files (default: 128).',
    )
    chunk_upload_csv_separator_sample_kb = fields.Integer(
        string='CSV Separator Detection Sample (KB)',
        default=1024,
        config_parameter='chunk_upload.csv_separator_sample_kb',
        help='How many kilobytes of a CSV file to decode when detecting the column separator. '
             'Increase if files have inconsistent separators in the first rows (default: 1024).',
    )
