from odoo import api, fields, models


class McpRequestLog(models.Model):
    _name = 'mcp.request.log'
    _description = 'MCP Request Log'
    _order = 'create_date desc'

    apikey_id = fields.Many2one('res.users.apikeys', ondelete='cascade', index=True)
    user_id = fields.Many2one('res.users', index=True)
    method = fields.Char(required=True)
    target = fields.Char(help="Tool/resource/prompt name, if any.")
    model_name = fields.Char()
    duration_ms = fields.Integer()
    is_error = fields.Boolean()
    error_message = fields.Text()
    request_id = fields.Char()
    ip = fields.Char()

    _sql_constraints = [
        ('duration_ms_positive', 'CHECK(duration_ms >= 0)', "Duration cannot be negative."),
    ]

    def init(self):
        self.env.cr.execute(
            "CREATE INDEX IF NOT EXISTS mcp_request_log_apikey_create_date_idx "
            "ON mcp_request_log (apikey_id, create_date)"
        )

    @api.model
    def _log(self, *, apikey_id, user_id, method, target=None, model_name=None,
              duration_ms=0, is_error=False, error_message=None, request_id=None, ip=None):
        self.sudo().create([{
            'apikey_id': apikey_id,
            'user_id': user_id,
            'method': method,
            'target': target,
            'model_name': model_name,
            'duration_ms': duration_ms,
            'is_error': is_error,
            'error_message': (error_message or '')[:2000] or False,
            'request_id': request_id,
            'ip': ip,
        }])

    @api.model
    def _check_rate_limit(self, apikey_id):
        limit = int(self.env['ir.config_parameter'].sudo().get_param(
            'mcp_server.rate_limit_per_minute', 60))
        self.env.cr.execute(
            "SELECT count(*) FROM mcp_request_log "
            "WHERE apikey_id = %s AND create_date > now() - interval '1 minute'",
            [apikey_id],
        )
        count = self.env.cr.fetchone()[0]
        return count < limit

    @api.model
    def _check_rate_limit_ip(self, ip, config_param, default):
        """Same window-count shape as _check_rate_limit, keyed on the caller's
        IP instead of an apikey_id, for the pre-authentication OAuth endpoints."""
        limit = int(self.env['ir.config_parameter'].sudo().get_param(config_param, default))
        self.env.cr.execute(
            "SELECT count(*) FROM mcp_request_log "
            "WHERE ip = %s AND create_date > now() - interval '1 minute'",
            [ip],
        )
        count = self.env.cr.fetchone()[0]
        return count < limit

    @api.model
    def _prune(self):
        days = int(self.env['ir.config_parameter'].sudo().get_param(
            'mcp_server.log_retention_days', 90))
        self.sudo().search([('create_date', '<', fields.Datetime.subtract(fields.Datetime.now(), days=days))]).unlink()
