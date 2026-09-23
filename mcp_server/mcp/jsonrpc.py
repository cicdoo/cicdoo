# JSON-RPC 2.0 envelope helpers and MCP (2026-07-28) error codes.
# Codes verified against the scraped spec (web.scraper.run #1, action 490):
# specification/2026-07-28/basic/index -> "Error Codes".

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# MCP-reserved sub-range (-32020..-32099), defined by the 2026-07-28 spec.
HEADER_MISMATCH = -32020
MISSING_REQUIRED_CLIENT_CAPABILITY = -32021
UNSUPPORTED_PROTOCOL_VERSION = -32022

# Application-defined code, deliberately outside -32768..-32000 per the
# spec's own allocation guidance for non-core error codes.
RATE_LIMITED = 42900


class McpError(Exception):
    """A protocol-level JSON-RPC error, as opposed to a Tool Execution Error."""

    def __init__(self, code, message, http_status=400, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.data = data


def ok(request_id, result):
    return {'jsonrpc': '2.0', 'id': request_id, 'result': result}


def error(request_id, code, message, data=None):
    err = {'code': code, 'message': message}
    if data is not None:
        err['data'] = data
    return {'jsonrpc': '2.0', 'id': request_id, 'error': err}
