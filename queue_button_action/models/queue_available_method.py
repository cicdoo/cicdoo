# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class QueueAvailableMethod(models.Model):  # Changed from TransientModel to Model
    """Cache of public methods for a given model.
    Records are populated on demand (via the Load Methods button)."""

    _name = 'queue.available.method'
    _description = 'Queue – Available Model Method'
    _rec_name = 'name'
    _order = 'model_id, name'

    model_id = fields.Many2one('ir.model', string='Model', required=True, ondelete='cascade')
    name = fields.Char(string='Method Name', required=True)
    
    # Add a unique constraint to prevent duplicates
    _sql_constraints = [
        ('unique_model_method', 'UNIQUE(model_id, name)', 'Method already exists for this model!'),
    ]

    @api.model
    def populate_for_model(self, model_id):
        """Create records for all public methods of the given model.
        Existing records for this model are cleared first.
        Returns the number of records created."""
        ir_model = self.env['ir.model'].browse(model_id)
        if not ir_model.exists():
            return 0

        model_name = ir_model.model
        try:
            model_instance = self.env[model_name]
        except KeyError:
            _logger.warning('populate_for_model: unknown model %s', model_name)
            return 0

        # Clear stale records for this model before repopulating.
        self.search([('model_id', '=', model_id)]).unlink()

        methods = [
            name for name in dir(model_instance)
            if not name.startswith('_')
        ]

        records = self.create([
            {'model_id': model_id, 'name': name}
            for name in sorted(methods)
        ])

        _logger.info(
            'populate_for_model(%s): created %d method records',
            model_name, len(records),
        )
        return len(records)