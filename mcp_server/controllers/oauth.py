import json
from datetime import timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

from odoo import fields, http
from odoo.exceptions import ValidationError
from odoo.http import request

from ..mcp import security
from ..models.mcp_oauth_code import McpOauthCodeError

_TRUE_VALUES = ('True', 'true', '1')


def _bool_param(icp, key, default):
    return icp.get_param(key, default) in _TRUE_VALUES


def _append_params(url, params):
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.update({k: v for k, v in params.items() if v})
    return urlunsplit(parts._replace(query=urlencode(query)))


def _oauth_error(status, error, description=None):
    body = {'error': error}
    if description:
        body['error_description'] = description
    return request.make_json_response(body, status=status)


def _log_oauth(ip, method, user_id=None, is_error=False, error_message=None):
    request.env['mcp.request.log'].sudo()._log(
        apikey_id=None, user_id=user_id, method=method,
        is_error=is_error, error_message=error_message, ip=ip,
    )


class MCPOAuthController(http.Controller):

    # -- Discovery -----------------------------------------------------

    @http.route(['/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource/mcp'],
                type='http', auth='public', methods=['GET'], csrf=False, save_session=False)
    def oauth_protected_resource_metadata(self, **kw):
        base_url = request.httprequest.url_root.rstrip('/')
        return request.make_json_response({
            'resource': security.canonical_server_uri(base_url),
            'authorization_servers': [base_url],
            'bearer_methods_supported': ['header'],
            'scopes_supported': ['mcp'],
        })

    @http.route('/.well-known/oauth-authorization-server', type='http', auth='public',
                methods=['GET'], csrf=False, save_session=False)
    def oauth_authorization_server_metadata(self, **kw):
        icp = request.env['ir.config_parameter'].sudo()
        base_url = request.httprequest.url_root.rstrip('/')
        metadata = {
            'issuer': base_url,
            'authorization_endpoint': '%s/mcp/oauth/authorize' % base_url,
            'token_endpoint': '%s/mcp/oauth/token' % base_url,
            'response_types_supported': ['code'],
            'grant_types_supported': ['authorization_code'],
            'code_challenge_methods_supported': ['S256'],
            'token_endpoint_auth_methods_supported': ['none'],
            'scopes_supported': ['mcp'],
        }
        if _bool_param(icp, 'mcp_server.oauth_dynamic_registration_enabled', 'True'):
            metadata['registration_endpoint'] = '%s/mcp/oauth/register' % base_url
        return request.make_json_response(metadata)

    # -- Dynamic Client Registration (RFC 7591) -------------------------

    @http.route('/mcp/oauth/register', type='http', auth='public', methods=['POST'],
                csrf=False, save_session=False)
    def oauth_register(self, **kw):
        env = request.env
        icp = env['ir.config_parameter'].sudo()
        ip = request.httprequest.remote_addr

        if not _bool_param(icp, 'mcp_server.oauth_dynamic_registration_enabled', 'True'):
            return _oauth_error(403, 'invalid_client_metadata', "Dynamic Client Registration is disabled")

        if not env['mcp.request.log']._check_rate_limit_ip(
                ip, 'mcp_server.oauth_register_rate_limit_per_minute', 10):
            return _oauth_error(429, 'invalid_client_metadata', "Rate limit exceeded")

        try:
            body = json.loads(request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return _oauth_error(400, 'invalid_client_metadata', "Invalid JSON body")

        redirect_uris = body.get('redirect_uris')
        if not isinstance(redirect_uris, list) or not redirect_uris:
            return _oauth_error(400, 'invalid_redirect_uri', "redirect_uris is required")

        auth_method = body.get('token_endpoint_auth_method', 'none')
        if auth_method != 'none':
            return _oauth_error(
                400, 'invalid_client_metadata',
                "Only public clients (token_endpoint_auth_method=none) are supported")

        try:
            client = env['mcp.oauth.client']._dcr_register(
                body.get('client_name'), redirect_uris, body.get('application_type', 'web'))
        except ValidationError as exc:
            _log_oauth(ip, 'oauth/register', is_error=True, error_message=str(exc))
            return _oauth_error(400, 'invalid_redirect_uri', str(exc))

        _log_oauth(ip, 'oauth/register')
        return request.make_json_response({
            'client_id': client.client_id,
            'client_id_issued_at': int(client.create_date.replace(tzinfo=timezone.utc).timestamp()),
            'redirect_uris': redirect_uris,
            'grant_types': ['authorization_code'],
            'response_types': ['code'],
            'token_endpoint_auth_method': 'none',
            'application_type': client.application_type,
        }, status=201)

    # -- Authorization endpoint (consent) --------------------------------

    def _get_client(self, env, client_id, redirect_uri):
        client = env['mcp.oauth.client'].sudo().search(
            [('client_id', '=', client_id), ('active', '=', True)], limit=1)
        if not client or not redirect_uri or not client._check_redirect_uri(redirect_uri):
            return None
        return client

    @http.route('/mcp/oauth/authorize', type='http', auth='user', methods=['GET'])
    def oauth_authorize(self, **kw):
        env = request.env
        base_url = request.httprequest.url_root.rstrip('/')
        redirect_uri = kw.get('redirect_uri')
        state = kw.get('state')

        client = self._get_client(env, kw.get('client_id'), redirect_uri)
        if not client:
            return request.render('mcp_server.oauth_error_page', {
                'message': "Unknown MCP client or unregistered redirect URI.",
            })

        if kw.get('response_type') != 'code':
            return request.redirect(
                _append_params(redirect_uri, {'error': 'unsupported_response_type', 'state': state}),
                local=False)
        if kw.get('code_challenge_method') != 'S256' or not kw.get('code_challenge'):
            return request.redirect(
                _append_params(redirect_uri, {'error': 'invalid_request', 'state': state}), local=False)
        resource = kw.get('resource')
        if resource and not security.validate_resource(resource, base_url):
            return request.redirect(
                _append_params(redirect_uri, {'error': 'invalid_target', 'state': state}), local=False)

        if not env.user._is_internal():
            return request.render('mcp_server.oauth_error_page', {
                'message': "Only internal users can authorize MCP OAuth clients.",
            })

        return request.render('mcp_server.oauth_authorize', {
            'client': client,
            'redirect_uri': redirect_uri,
            'redirect_host': urlparse(redirect_uri).hostname,
            'state': state or '',
            'code_challenge': kw.get('code_challenge'),
            'resource': resource or '',
            'csrf_token': request.csrf_token(),
        })

    @http.route('/mcp/oauth/authorize', type='http', auth='user', methods=['POST'])
    def oauth_authorize_submit(self, **kw):
        env = request.env
        base_url = request.httprequest.url_root.rstrip('/')
        redirect_uri = kw.get('redirect_uri')
        state = kw.get('state')

        client = self._get_client(env, kw.get('client_id'), redirect_uri)
        if not client:
            return request.render('mcp_server.oauth_error_page', {
                'message': "Unknown MCP client or unregistered redirect URI.",
            })

        if kw.get('action') != 'allow':
            return request.redirect(
                _append_params(redirect_uri, {'error': 'access_denied', 'state': state}), local=False)

        if not env.user._is_internal():
            return request.render('mcp_server.oauth_error_page', {
                'message': "Only internal users can authorize MCP OAuth clients.",
            })

        code_challenge = kw.get('code_challenge')
        if not code_challenge:
            return request.redirect(
                _append_params(redirect_uri, {'error': 'invalid_request', 'state': state}), local=False)
        resource = kw.get('resource') or None
        if resource and not security.validate_resource(resource, base_url):
            return request.redirect(
                _append_params(redirect_uri, {'error': 'invalid_target', 'state': state}), local=False)

        code = env['mcp.oauth.code']._issue(client, env.user, redirect_uri, code_challenge, resource)
        return request.redirect(_append_params(redirect_uri, {'code': code, 'state': state}), local=False)

    # -- Token endpoint ---------------------------------------------------

    @http.route('/mcp/oauth/token', type='http', auth='public', methods=['POST'],
                csrf=False, save_session=False)
    def oauth_token(self, **kw):
        env = request.env
        icp = env['ir.config_parameter'].sudo()
        ip = request.httprequest.remote_addr
        base_url = request.httprequest.url_root.rstrip('/')

        if not env['mcp.request.log']._check_rate_limit_ip(
                ip, 'mcp_server.oauth_token_rate_limit_per_minute', 30):
            return _oauth_error(429, 'invalid_request', "Rate limit exceeded")

        if kw.get('grant_type') != 'authorization_code':
            _log_oauth(ip, 'oauth/token', is_error=True, error_message='unsupported_grant_type')
            return _oauth_error(400, 'unsupported_grant_type')

        code = kw.get('code')
        client_id = kw.get('client_id')
        redirect_uri = kw.get('redirect_uri')
        code_verifier = kw.get('code_verifier')
        resource = kw.get('resource') or None

        if not all([code, client_id, redirect_uri, code_verifier]):
            _log_oauth(ip, 'oauth/token', is_error=True, error_message='invalid_request')
            return _oauth_error(400, 'invalid_request', "Missing required parameter")

        client = env['mcp.oauth.client'].sudo().search(
            [('client_id', '=', client_id), ('active', '=', True)], limit=1)
        if not client:
            _log_oauth(ip, 'oauth/token', is_error=True, error_message='invalid_client')
            return _oauth_error(400, 'invalid_client')

        if resource and not security.validate_resource(resource, base_url):
            _log_oauth(ip, 'oauth/token', is_error=True, error_message='invalid_target')
            return _oauth_error(400, 'invalid_target')

        try:
            user = env['mcp.oauth.code']._consume(code, client_id, redirect_uri, code_verifier, resource)
        except McpOauthCodeError as exc:
            _log_oauth(ip, 'oauth/token', is_error=True, error_message=exc.error)
            return _oauth_error(400, exc.error)

        requested_days = int(icp.get_param('mcp_server.oauth_token_duration_days', 30))
        user_env = request.env(user=user.id)
        if not user_env.is_system():
            max_duration = max((group.api_key_duration for group in user.groups_id), default=1.0) or 1.0
            requested_days = min(requested_days, max_duration)
        expiration_date = fields.Datetime.add(fields.Datetime.now(), days=requested_days)

        key = user_env['res.users.apikeys']._generate_mcp_key(
            "OAuth: %s" % client.client_name, expiration_date)

        _log_oauth(ip, 'oauth/token', user_id=user.id)
        return request.make_json_response({
            'access_token': key,
            'token_type': 'Bearer',
            'expires_in': int(requested_days * 86400),
            'scope': 'mcp',
        })
