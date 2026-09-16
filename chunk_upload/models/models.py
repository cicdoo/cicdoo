import os
import shutil
import uuid
from datetime import timedelta

from odoo import api, fields, models
from odoo.tools import config


class ChunkUploadSession(models.Model):
    _name = 'chunk.upload.session'
    _description = 'Chunked Upload Session'

    session_token = fields.Char(
        required=True,
        index=True,
        default=lambda self: str(uuid.uuid4()),
        copy=False,
    )
    filename = fields.Char(required=True)
    total_chunks = fields.Integer(required=True)
    received_chunks = fields.Integer(default=0)
    # Cumulative bytes received so far, enforced against web.max_file_upload_size
    # by the upload controller so an assembled file can never exceed the limit.
    total_bytes = fields.Integer(default=0)
    # Target the session was authorised against at init time. The finalize
    # controller builds the attachment from THESE values, never from
    # client-supplied res_model/res_id, so an authorised session cannot be
    # redirected onto another record.
    thread_model = fields.Char()
    thread_id = fields.Integer()
    is_pending = fields.Boolean(default=False)
    state = fields.Selection([
        ('in_progress', 'In Progress'),
        ('complete', 'Complete'),
        ('failed', 'Failed'),
    ], default='in_progress', required=True)
    chunk_ids = fields.One2many('chunk.upload.chunk', 'session_id', string='Chunks')

    def _spool_dir(self):
        """Local-disk directory chunk bytes are spooled to for this session,
        instead of a DB bytea column. session_token is server-generated
        (uuid4), so it is safe to use directly as a path segment."""
        self.ensure_one()
        return os.path.join(config['data_dir'], 'chunk_upload', self.env.cr.dbname, self.session_token)

    def _cleanup_spool(self):
        for session in self:
            shutil.rmtree(session._spool_dir(), ignore_errors=True)

    @api.model
    def _cleanup_stale_sessions(self):
        """Scheduled action: remove non-complete sessions older than the stale
        window (default 6h) so abandoned uploads do not accumulate chunk data."""
        hours = int(self.env['ir.config_parameter'].sudo().get_str(
            'chunk_upload.stale_hours', '6'))
        cutoff = fields.Datetime.now() - timedelta(hours=max(1, hours))
        stale = self.search([
            ('create_date', '<', cutoff),
            ('state', '!=', 'complete'),
        ])
        stale._cleanup_spool()
        stale.chunk_ids.unlink()
        stale.unlink()


class ChunkUploadChunk(models.Model):
    _name = 'chunk.upload.chunk'
    _description = 'Chunked Upload - Individual Chunk'
    _order = 'chunk_index asc'

    session_id = fields.Many2one(
        'chunk.upload.session',
        required=True,
        ondelete='cascade',
        index=True,
    )
    chunk_index = fields.Integer(required=True)
    chunk_size = fields.Integer(required=True)
