from odoo import fields, models


class SqlDashboard(models.Model):
    _name = 'sql.dashboard.dashboard'
    _description = 'SQL Dashboard'
    _order = 'name'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    column_count = fields.Integer(default=2, help="Number of layout columns (1-4).")
    group_ids = fields.Many2many('res.groups', string="Visible To",
                                  help="Groups allowed to view this dashboard. Empty means "
                                       "every SQL Report user.")
    widget_ids = fields.One2many('sql.dashboard.widget', 'dashboard_id', string="Widgets")
    share_ids = fields.One2many('sql.dashboard.share', 'dashboard_id', string="Shares")
    share_count = fields.Integer(compute='_compute_share_count')

    def _compute_share_count(self):
        for dashboard in self:
            dashboard.share_count = len(dashboard.share_ids)

    def action_open_dashboard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'sql_dashboard.dashboard',
            'name': self.name,
            'target': 'current',
            'params': {'dashboard_id': self.id},
        }

    def action_quick_share(self):
        """Reuse the most recent still-valid share link, or create one. Always
        returns a fresh, up-to-date snapshot URL in a single call."""
        self.ensure_one()
        now = fields.Datetime.now()
        share = self.share_ids.filtered(
            lambda s: s.active and (not s.expires_at or s.expires_at > now)
        )[:1]
        if share:
            share.action_refresh_snapshot()
        else:
            share = self.env['sql.dashboard.share'].create({'dashboard_id': self.id})
        return {'id': share.id, 'url': share.full_url}

    def action_view_shares(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Shares',
            'res_model': 'sql.dashboard.share',
            'view_mode': 'list,form',
            'domain': [('dashboard_id', '=', self.id)],
            'context': {'default_dashboard_id': self.id},
        }

    def write(self, vals):
        if 'column_count' in vals:
            vals['column_count'] = max(1, min(4, int(vals['column_count'] or 1)))
        return super().write(vals)

    def get_dashboard_data(self):
        """Full dashboard payload for the OWL client action."""
        self.ensure_one()
        widgets = []
        for widget in self.widget_ids.sorted(lambda w: (w.column_index, w.sequence)):
            widgets.append(widget.get_widget_payload())
        return {
            'id': self.id,
            'name': self.name,
            'column_count': self.column_count,
            'widgets': widgets,
        }
