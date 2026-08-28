import logging
import uuid

from werkzeug.exceptions import Forbidden

from odoo import api, fields, models, _
from odoo.tools import consteq

_logger = logging.getLogger(__name__)


class SqlDashboardShare(models.Model):
    _name = 'sql.dashboard.share'
    _description = 'SQL Dashboard Share Link'
    _order = 'id desc'

    dashboard_id = fields.Many2one('sql.dashboard.dashboard', required=True, ondelete='cascade')
    access_token = fields.Char(required=True, default=lambda self: str(uuid.uuid4()), copy=False)
    active = fields.Boolean(default=True)
    snapshot_data = fields.Json(string="Frozen Snapshot", readonly=True)
    snapshot_taken_at = fields.Datetime(readonly=True)
    expires_at = fields.Datetime()
    full_url = fields.Char(compute='_compute_full_url')

    @api.depends('access_token')
    def _compute_full_url(self):
        for share in self:
            share.full_url = "%s/sql_dashboard/share/%s/%s" % (
                share.get_base_url(), share.id, share.access_token,
            )

    def _check_share_access(self, token):
        """Constant-time token check + expiry/active check. Raises Forbidden on failure."""
        self.ensure_one()
        token_ok = bool(token) and consteq(token, self.access_token)
        if not token_ok or not self.active or (self.expires_at and fields.Datetime.now() > self.expires_at):
            raise Forbidden(_("You don't have access to this dashboard."))
        return True

    def action_refresh_snapshot(self):
        for share in self:
            dashboard = share.dashboard_id.with_user(share.create_uid)
            widgets_data = []
            for widget in dashboard.widget_ids.sorted(lambda w: (w.column_index, w.sequence)):
                widget_as_owner = widget.with_user(share.create_uid)
                try:
                    data = widget_as_owner.get_widget_data()
                except Exception as e:
                    _logger.warning("Share %s: widget %s failed to refresh: %s", share.id, widget.id, e)
                    data = {'error': str(e)}
                widgets_data.append({
                    'id': widget.id,
                    'title': widget.title or widget.query_id.name,
                    'widget_type': widget.widget_type,
                    'column_index': widget.column_index,
                    'sequence': widget.sequence,
                    'size': widget.size,
                    'data': data,
                })
            share.snapshot_data = {
                'name': dashboard.name,
                'column_count': dashboard.column_count,
                'widgets': widgets_data,
            }
            share.snapshot_taken_at = fields.Datetime.now()
        return True
