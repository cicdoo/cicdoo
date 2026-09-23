import base64
import hashlib
import secrets

from odoo import api, fields, models
from odoo.addons.base.models.res_users import KEY_CRYPT_CONTEXT

CODE_BYTES = 32
INDEX_SIZE = 12
CODE_LIFETIME_MINUTES = 2
PRUNE_GRACE_DAYS = 1


class McpOauthCodeError(Exception):
    """Carries an RFC 6749 (or RFC 8707) 'error' value for the controller to relay."""

    def __init__(self, error):
        super().__init__(error)
        self.error = error


class McpOauthCode(models.Model):
    _name = 'mcp.oauth.code'
    _description = 'MCP OAuth Authorization Code'

    code_hash = fields.Char(required=True)
    code_index = fields.Char(required=True, index=True)
    client_id = fields.Many2one('mcp.oauth.client', required=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    redirect_uri = fields.Char(required=True)
    code_challenge = fields.Char(required=True)
    resource = fields.Char()
    expires_at = fields.Datetime(required=True)
    used = fields.Boolean(default=False)

    @api.model
    def _issue(self, client, user, redirect_uri, code_challenge, resource):
        code = secrets.token_urlsafe(CODE_BYTES)
        self.sudo().create({
            'code_hash': KEY_CRYPT_CONTEXT.hash(code),
            'code_index': code[:INDEX_SIZE],
            'client_id': client.id,
            'user_id': user.id,
            'redirect_uri': redirect_uri,
            'code_challenge': code_challenge,
            'resource': resource or False,
            'expires_at': fields.Datetime.add(fields.Datetime.now(), minutes=CODE_LIFETIME_MINUTES),
        })
        return code

    @api.model
    def _consume(self, code, client_id, redirect_uri, code_verifier, resource):
        """Verifies and burns a code in one transaction. Raises McpOauthCodeError
        on any mismatch instead of returning falsy, so replay/tampering can't be
        confused with "not found"."""
        self.env.cr.execute(
            "SELECT id FROM mcp_oauth_code WHERE code_index = %s FOR UPDATE",
            [code[:INDEX_SIZE]],
        )
        row = self.env.cr.fetchone()
        if not row:
            raise McpOauthCodeError('invalid_grant')

        record = self.sudo().browse(row[0])
        if not KEY_CRYPT_CONTEXT.verify(code, record.code_hash):
            raise McpOauthCodeError('invalid_grant')
        if record.used or record.expires_at < fields.Datetime.now():
            raise McpOauthCodeError('invalid_grant')
        if record.client_id.client_id != client_id or record.redirect_uri != redirect_uri:
            raise McpOauthCodeError('invalid_grant')

        if not code_verifier:
            raise McpOauthCodeError('invalid_request')
        digest = hashlib.sha256(code_verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b'=').decode()
        if challenge != record.code_challenge:
            raise McpOauthCodeError('invalid_grant')

        if (record.resource or None) != (resource or None):
            raise McpOauthCodeError('invalid_target')

        record.used = True
        return record.user_id

    @api.model
    def _prune(self):
        self.sudo().search([
            ('expires_at', '<', fields.Datetime.subtract(fields.Datetime.now(), days=PRUNE_GRACE_DAYS)),
        ]).unlink()
