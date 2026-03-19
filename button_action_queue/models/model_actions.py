# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class ModelActions(models.Model):
    """Registry of public methods available on a given model.
    Records are created on demand when a user selects a model on the
    button.action.queue configuration form."""

    _name = 'model.actions'
    _description = 'Model Available Actions'
    _rec_name = 'name'
    _order = 'model_id, name'

    model_id = fields.Many2one(
        'ir.model',
        string='Model',
        required=True,
        ondelete='cascade',
        index=True,
    )
    name = fields.Char(string='Method Name', required=True)

    _sql_constraints = [
        (
            'unique_model_action',
            'UNIQUE(model_id, name)',
            'This method already exists for the selected model.',
        ),
    ]

    @api.model
    def populate_for_model(self, model_id):
        """Ensure model.actions records exist for every public method of
        *model_id*.  Only missing entries are created; existing ones are kept.
        Returns the total number of records for that model after the call."""
        ir_model = self.env['ir.model'].browse(model_id)
        if not ir_model.exists():
            return 0

        model_name = ir_model.model
        try:
            model_instance = self.env[model_name]
        except KeyError:
            _logger.warning('populate_for_model: unknown model %s', model_name)
            return 0

        public_methods = sorted(
            name for name in dir(model_instance) if not name.startswith('_')
        )

        existing_names = set(
            self.search([('model_id', '=', model_id)]).mapped('name')
        )

        new_entries = [
            {'model_id': model_id, 'name': m}
            for m in public_methods
            if m not in existing_names
        ]

        if new_entries:
            self.create(new_entries)
            _logger.info(
                'populate_for_model(%s): created %d new action records',
                model_name, len(new_entries),
            )

        return self.search_count([('model_id', '=', model_id)])
