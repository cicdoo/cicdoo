import uuid
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ChunkUploadSession(models.Model):
    _name = 'chunk.upload.session'
    _description = 'Chunked Upload Session'
    _order = 'create_date desc'

    session_token = fields.Char(
        required=True,
        index=True,
        default=lambda self: str(uuid.uuid4()),
        copy=False,
    )
    filename = fields.Char(required=True)
    total_chunks = fields.Integer(required=True)
    received_chunks = fields.Integer(default=0)
    state = fields.Selection([
        ('in_progress', 'In Progress'),
        ('complete', 'Complete'),
        ('failed', 'Failed'),
    ], default='in_progress', required=True)
    chunk_ids = fields.One2many('chunk.upload.chunk', 'session_id', string='Chunks')

    _sql_constraints = [
        ('chunk_session_token_unique', 'unique(session_token)', 'Session token must be unique.'),
        ('chunk_total_chunks_positive', 'CHECK(total_chunks >= 1)', 'Total chunks must be at least 1.'),
        ('chunk_received_non_negative', 'CHECK(received_chunks >= 0)', 'Received chunks must be non-negative.'),
    ]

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

    @api.constrains('received_chunks', 'total_chunks')
    def _check_received_bounds(self):
        for record in self:
            if record.received_chunks > record.total_chunks:
                raise ValidationError('Received chunks cannot exceed total chunks.')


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
    data = fields.Binary(attachment=False, required=True)

    _sql_constraints = [
        ('chunk_unique_per_session', 'unique(session_id, chunk_index)', 'Chunk index must be unique per session.'),
        ('chunk_index_non_negative', 'CHECK(chunk_index >= 0)', 'Chunk index must be non-negative.'),
    ]
