# -*- coding: utf-8 -*-
from odoo import api, fields, models


class ButtonActionQueue(models.Model):
    """Configuration record that marks a (model, action) pair for background
    queuing.  When the user clicks a button that maps to a configured pair, the
    call is intercepted and deferred to a scheduled action."""

    _name = 'button.action.queue'
    _description = 'Button Action Queue Configuration'
    _order = 'model_name, action_name'
    _rec_name = 'action_name'

    model_id = fields.Many2one(
        'ir.model',
        string='Model',
        required=True,
        ondelete='cascade',
    )
    model_name = fields.Char(
        related='model_id.model',
        string='Model Name',
        store=True,
        readonly=True,
    )
    action_id = fields.Many2one(
        'model.actions',
        string='Action',
        domain="[('model_id', '=', model_id)]",
        ondelete='set null',
    )
    action_name = fields.Char(
        string='Action Name',
        compute='_compute_action_name',
        store=True,
        readonly=True,
    )
    active = fields.Boolean(default=True)

    _sql_constraints = [
        (
            'unique_model_action',
            'UNIQUE(model_id, action_id)',
            'A queue rule for this model/action combination already exists.',
        ),
    ]

    # ── Onchange ─────────────────────────────────────────────────────────────

    @api.onchange('model_id')
    def _onchange_model_id(self):
        self.action_id = False
        if self.model_id:
            self.env['model.actions'].populate_for_model(self.model_id.id)

    # ── Computed fields ───────────────────────────────────────────────────────

    @api.depends('action_id')
    def _compute_action_name(self):
        for rec in self:
            rec.action_name = rec.action_id.name if rec.action_id else False

    # ── Helper used by the controller ─────────────────────────────────────────

    @api.model
    def is_queued(self, model_name, action_name):
        """Return True if the (model, action) pair is configured and active."""
        return bool(
            self.search_count([
                ('model_name', '=', model_name),
                ('action_name', '=', action_name),
                ('active', '=', True),
            ])
        )
