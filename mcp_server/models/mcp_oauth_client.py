import secrets
from urllib.parse import urlparse

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class McpOauthClient(models.Model):
    _name = 'mcp.oauth.client'
    _description = 'MCP OAuth Client'
    _rec_name = 'client_name'

    client_id = fields.Char(required=True, readonly=True, index=True, copy=False)
    client_name = fields.Char(required=True, readonly=True)
    redirect_uris = fields.Text(required=True, readonly=True, help="One URI per line.")
    token_endpoint_auth_method = fields.Char(default='none', readonly=True)
    application_type = fields.Selection(
        [('native', "Native"), ('web', "Web")], default='web', readonly=True)
    active = fields.Boolean(default=True)

    _sql_constraints = [
        ('client_id_uniq', 'unique(client_id)', "client_id must be unique."),
    ]

    @api.model
    def _validate_redirect_uri(self, uri):
        parsed = urlparse(uri)
        if parsed.scheme == 'https' and parsed.netloc:
            return
        if parsed.scheme in ('http', 'https') and parsed.hostname in ('localhost', '127.0.0.1', '::1'):
            return
        raise ValidationError("Redirect URI must be HTTPS or a loopback address: %s" % uri)

    @api.model
    def _dcr_register(self, name, redirect_uris, application_type='web'):
        """RFC 7591 Dynamic Client Registration. Public clients only: no
        client_secret is ever generated or stored."""
        if not redirect_uris:
            raise ValidationError("At least one redirect_uri is required.")
        for uri in redirect_uris:
            self._validate_redirect_uri(uri)
        return self.sudo().create({
            'client_id': secrets.token_urlsafe(24),
            'client_name': name or "Unnamed MCP Client",
            'redirect_uris': '\n'.join(redirect_uris),
            'token_endpoint_auth_method': 'none',
            'application_type': application_type if application_type in ('native', 'web') else 'web',
        })

    def _check_redirect_uri(self, uri):
        """Exact string match only, per spec: 'Authorization servers MUST
        validate exact redirect URIs against pre-registered values'."""
        self.ensure_one()
        return uri in (self.redirect_uris or '').splitlines()
