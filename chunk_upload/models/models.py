import uuid
from datetime import timedelta

from odoo import api, fields, models


class ChunkUploadSession(models.Model):
    _name = 'chunk.upload.session'
    _description = 'Chunked Upload Session'

    _sql_constraints = [
        ('session_token_uniq', 'unique(session_token)', 'The session token must be unique.'),
    ]

    user_id = fields.Many2one(
        'res.users',
        string='Owner',
        required=True,
        index=True,
        default=lambda self: self.env.uid,
        ondelete='cascade',
        readonly=True,
    )
    session_token = fields.Char(
        required=True,
        index=True,
        default=lambda self: str(uuid.uuid4()),
        copy=False,
    )
    filename = fields.Char(required=True)
    total_chunks = fields.Integer(required=True)
    received_chunks = fields.Integer(
        compute='_compute_received_chunks', store=True)
    state = fields.Selection([
        ('in_progress', 'In Progress'),
        ('complete', 'Complete'),
        ('failed', 'Failed'),
    ], default='in_progress', required=True)
    chunk_ids = fields.One2many('chunk.upload.chunk', 'session_id', string='Chunks')

    @api.depends('chunk_ids')
    def _compute_received_chunks(self):
        for session in self:
            session.received_chunks = len(session.chunk_ids)

    @api.model
    def _cleanup_stale_sessions(self):
        """Scheduled action: remove sessions older than 24 hours that are not complete."""
        cutoff = fields.Datetime.now() - timedelta(hours=24)
        stale = self.search([
            ('create_date', '<', cutoff),
            ('state', '!=', 'complete'),
        ])
        stale.chunk_ids.unlink()
        stale.unlink()


class ChunkUploadChunk(models.Model):
    _name = 'chunk.upload.chunk'
    _description = 'Chunked Upload - Individual Chunk'
    _order = 'chunk_index asc'
    _sql_constraints = [
        ('session_chunk_uniq', 'unique(session_id, chunk_index)',
         'This chunk was already received for the session.'),
    ]

    session_id = fields.Many2one(
        'chunk.upload.session',
        required=True,
        ondelete='cascade',
        index=True,
    )
    chunk_index = fields.Integer(required=True)
    data = fields.Binary(attachment=False, required=True)
