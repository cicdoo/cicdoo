# Per-request protocol metadata (_meta), per spec basic/index "General fields -> _meta".
# This server implements exactly one protocol revision.

from . import jsonrpc

SUPPORTED_VERSION = '2026-07-28'
SERVER_NAME = 'Odoo MCP Server'
SERVER_VERSION = '18.0.1.0.0'

_PROTOCOL_VERSION_KEY = 'io.modelcontextprotocol/protocolVersion'
_CLIENT_CAPABILITIES_KEY = 'io.modelcontextprotocol/clientCapabilities'
_CLIENT_INFO_KEY = 'io.modelcontextprotocol/clientInfo'
_SERVER_INFO_KEY = 'io.modelcontextprotocol/serverInfo'


def parse_request_meta(params):
    """Validate the required per-request _meta fields.

    A request missing protocolVersion or clientCapabilities is malformed:
    the spec mandates JSON-RPC -32602 / HTTP 400 for this.
    """
    meta = (params or {}).get('_meta') or {}

    protocol_version = meta.get(_PROTOCOL_VERSION_KEY)
    if not protocol_version:
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS,
            "Missing required _meta field: %s" % _PROTOCOL_VERSION_KEY,
            http_status=400,
        )

    client_capabilities = meta.get(_CLIENT_CAPABILITIES_KEY)
    if client_capabilities is None:
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS,
            "Missing required _meta field: %s" % _CLIENT_CAPABILITIES_KEY,
            http_status=400,
        )

    if protocol_version != SUPPORTED_VERSION:
        raise jsonrpc.McpError(
            jsonrpc.UNSUPPORTED_PROTOCOL_VERSION,
            "Unsupported protocol version: %s" % protocol_version,
            http_status=400,
            data={'supportedVersions': [SUPPORTED_VERSION]},
        )

    return {
        'protocolVersion': protocol_version,
        'clientCapabilities': client_capabilities,
        'clientInfo': meta.get(_CLIENT_INFO_KEY),
    }


def build_response_meta():
    return {_SERVER_INFO_KEY: {'name': SERVER_NAME, 'version': SERVER_VERSION}}
