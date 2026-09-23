import base64
import re
from urllib.parse import urlparse

from . import jsonrpc

_BEARER_RE = re.compile(r'^Bearer\s+(.+)$', re.IGNORECASE)
_B64_PREFIX = '=?base64?'
_B64_SUFFIX = '?='
_LOGICAL_OPS = {'&', '|', '!'}
_NAME_METHODS = {'tools/call', 'resources/read', 'prompts/get'}


class OriginError(Exception):
    pass


def _decode_header_value(value):
    """Decode the '=?base64?...?=' sentinel format (Streamable HTTP
    Value Encoding) used when a header value isn't safe plain ASCII."""
    if value is not None and value.startswith(_B64_PREFIX) and value.endswith(_B64_SUFFIX):
        payload = value[len(_B64_PREFIX):-len(_B64_SUFFIX)]
        try:
            return base64.b64decode(payload).decode('utf-8')
        except Exception:
            return None
    return value


def authenticate(env, httprequest):
    """Returns (apikey_id, user_id), both None if the Bearer token is
    missing or invalid for the 'mcp' scope."""
    match = _BEARER_RE.match(httprequest.headers.get('Authorization', ''))
    if not match:
        return None, None
    token = match.group(1).strip()
    return env['res.users.apikeys'].sudo()._check_credentials_mcp(token)


def validate_origin(env, httprequest):
    """Only reject when Origin is present and not allow-listed, per spec:
    servers MUST validate Origin to prevent DNS rebinding attacks."""
    origin = httprequest.headers.get('Origin')
    if not origin:
        return
    allowed = env['ir.config_parameter'].sudo().get_param('mcp_server.allowed_origins', '')
    allowed_list = [o.strip() for o in allowed.split(',') if o.strip()]
    if origin not in allowed_list:
        raise OriginError("Origin not allowed: %s" % origin)


def check_rate_limit(env, apikey_id):
    return env['mcp.request.log']._check_rate_limit(apikey_id)


def resource_metadata_url(base_url):
    return "%s/.well-known/oauth-protected-resource" % base_url


def canonical_server_uri(base_url):
    return "%s/mcp" % base_url


def validate_resource(resource, base_url):
    """Compares a client-supplied 'resource' against this server's canonical
    URI (RFC 8707 Section 2): case-insensitive scheme/host, no trailing
    slash, no fragment."""
    if not resource:
        return False
    parsed = urlparse(resource)
    if parsed.fragment:
        return False
    normalized = "%s://%s%s" % (
        parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip('/'))
    return normalized == canonical_server_uri(base_url)


def validate_headers(httprequest, method, params):
    """Standard Request Headers (Streamable HTTP transport): every header
    mirroring a body field MUST match it, or the request is HeaderMismatch."""
    headers = httprequest.headers
    meta = (params or {}).get('_meta') or {}

    protocol_header = headers.get('MCP-Protocol-Version')
    body_version = meta.get('io.modelcontextprotocol/protocolVersion')
    if not protocol_header or protocol_header != body_version:
        raise jsonrpc.McpError(
            jsonrpc.HEADER_MISMATCH,
            "MCP-Protocol-Version header missing or does not match body", http_status=400)

    method_header = headers.get('Mcp-Method')
    if not method_header or method_header != method:
        raise jsonrpc.McpError(
            jsonrpc.HEADER_MISMATCH,
            "Mcp-Method header missing or does not match body method", http_status=400)

    if method in _NAME_METHODS:
        expected = (params or {}).get('name') or (params or {}).get('uri')
        actual = _decode_header_value(headers.get('Mcp-Name'))
        if not actual or actual != expected:
            raise jsonrpc.McpError(
                jsonrpc.HEADER_MISMATCH,
                "Mcp-Name header missing or does not match body", http_status=400)


def validate_domain(domain):
    """Structural-only validation: never eval()/safe_eval(), just checks the
    shape of a native JSON domain list before it reaches the ORM."""
    if domain is None:
        return []
    if not isinstance(domain, list):
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "domain must be a list", http_status=400)
    for item in domain:
        if item in _LOGICAL_OPS:
            continue
        if isinstance(item, (list, tuple)) and len(item) == 3:
            continue
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS, "Invalid domain entry: %r" % (item,), http_status=400)
    return domain
