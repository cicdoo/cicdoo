# -*- coding: utf-8 -*-
from odoo import api, fields, models


class ButtonActionQueue(models.Model):
    """Configuration record that marks a (model, action) pair or a server
    action for background queuing.  When the user triggers a configured
    action, the call is intercepted and deferred to a background thread."""

    _name = 'button.action.queue'
    _description = 'Button Action Queue Configuration'
    _order = 'model_name, action_name'
    _rec_name = 'display_name'

    queue_type = fields.Selection(
        [
            ('button', 'Button Method'),
            ('server_action', 'Server Action'),
        ],
        string='Type',
        default='button',
        required=True,
    )

    # ── Button method fields ─────────────────────────────────────────────────
    model_id = fields.Many2one(
        'ir.model',
        string='Model',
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

    # ── Server action fields ─────────────────────────────────────────────────
    server_action_id = fields.Many2one(
        'ir.actions.server',
        string='Server Action',
        ondelete='cascade',
    )

    active = fields.Boolean(default=True)

    _sql_constraints = [
        (
            'unique_model_action',
            'UNIQUE(model_id, action_id)',
            'A queue rule for this model/action combination already exists.',
        ),
        (
            'unique_server_action',
            'UNIQUE(server_action_id)',
            'A queue rule for this server action already exists.',
        ),
    ]

    # ── Display name ─────────────────────────────────────────────────────────

    @api.depends('queue_type', 'action_name', 'server_action_id')
    def _compute_display_name(self):
        for rec in self:
            if rec.queue_type == 'server_action' and rec.server_action_id:
                rec.display_name = rec.server_action_id.name
            elif rec.action_name:
                rec.display_name = rec.action_name
            else:
                rec.display_name = rec._name

    # ── Onchange ─────────────────────────────────────────────────────────────

    @api.onchange('queue_type')
    def _onchange_queue_type(self):
        if self.queue_type == 'server_action':
            self.model_id = False
            self.action_id = False
        else:
            self.server_action_id = False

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

    # ── Helpers used by controllers ───────────────────────────────────────────

    @api.model
    def is_queued(self, model_name, action_name):
        """Return True if the (model, action) pair is configured and active."""
        return bool(
            self.search_count([
                ('queue_type', '=', 'button'),
                ('model_name', '=', model_name),
                ('action_name', '=', action_name),
                ('active', '=', True),
            ])
        )

    @api.model
    def is_server_action_queued(self, server_action_id):
        """Return True if the server action is configured for background queuing."""
        return bool(
            self.search_count([
                ('queue_type', '=', 'server_action'),
                ('server_action_id', '=', server_action_id),
                ('active', '=', True),
            ])
        )
