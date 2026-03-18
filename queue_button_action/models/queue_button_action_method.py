# -*- coding: utf-8 -*-
from odoo import api, fields, models, _


class QueueButtonActionMethod(models.Model):
    _name = 'queue.button.action.method'
    _description = 'Queue Button Action – Method Configuration'
    _order = 'model_id, method_name'
    _rec_name = 'method_name'

    model_id = fields.Many2one(
        'ir.model',
        string='Model',
        required=True,
        ondelete='cascade',
    )
    model_name = fields.Char(
        related='model_id.model',
        store=True,
        readonly=True,
    )
    method_id = fields.Many2one(
        'queue.available.method',
        string='Method',
        domain="[('model_id', '=', model_id)]",
        ondelete='set null',
    )
    # Persisted independently — retains value after transient record vacuum.
    method_name = fields.Char(
        string='Method Name',
        required=True,
    )

    active = fields.Boolean(default=True)
    description = fields.Char(string='Description')

    _sql_constraints = [
        (
            'unique_model_method',
            'UNIQUE(model_id, method_name)',
            'A queue rule for this model/method combination already exists.',
        ),
    ]

    @api.onchange('model_id')
    def _onchange_model_id(self):
        self.method_id = False
        self.method_name = False

    @api.onchange('method_id')
    def _onchange_method_id(self):
        if self.method_id:
            self.method_name = self.method_id.name
        else:
            self.method_name = False

    @api.model
    def create(self, vals_list):
        """Ensure method_name is set when creating from method_id"""
        # Handle both single record and multi-record creation
        if isinstance(vals_list, dict):
            vals_list = [vals_list]
        
        for vals in vals_list:
            if vals.get('method_id') and not vals.get('method_name'):
                method = self.env['queue.available.method'].browse(vals['method_id'])
                if method.exists():
                    vals['method_name'] = method.name
                    
        return super().create(vals_list)

    def write(self, vals):
        """Ensure method_name is updated when method_id changes"""
        if vals.get('method_id') and not vals.get('method_name'):
            method = self.env['queue.available.method'].browse(vals['method_id'])
            if method.exists():
                vals['method_name'] = method.name
        elif 'method_id' in vals and not vals.get('method_id'):
            vals['method_name'] = False
        return super().write(vals)

    def action_load_methods(self):
        self.ensure_one()
        if not self.model_id:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Warning'),
                    'message': _('Please select a model first.'),
                    'type': 'warning',
                    'sticky': False,
                },
            }
        
        # Check if queue.available.method exists
        if 'queue.available.method' not in self.env:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Error'),
                    'message': _('The queue.available.method model is not available.'),
                    'type': 'danger',
                    'sticky': True,
                },
            }
            
        count = self.env['queue.available.method'].populate_for_model(self.model_id.id)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Methods Loaded'),
                'message': _('%s method(s) loaded for %s.') % (count, self.model_id.name),
                'type': 'success',
                'sticky': False,
            },
        }

    @api.model
    def is_queued(self, model_name, method_name):
        return bool(
            self.search_count([
                ('model_name', '=', model_name),
                ('method_name', '=', method_name),
                ('active', '=', True),
            ])
        )