import json
import logging
import time

from odoo import http
from odoo.http import request

from ..mcp import completion, discover, jsonrpc, meta, prompts, resources, security, tools

_logger = logging.getLogger(__name__)

DISPATCH = {
    'server/discover': discover.handle_discover,
    'tools/list': tools.handle_tools_list,
    'tools/call': tools.handle_tools_call,
    'resources/list': resources.handle_resources_list,
    'resources/read': resources.handle_resources_read,
    'resources/templates/list': resources.handle_resources_templates_list,
    'prompts/list': prompts.handle_prompts_list,
    'prompts/get': prompts.handle_prompts_get,
    'completion/complete': completion.handle_completion_complete,
}


def _extract_target(method, params):
    if method == 'tools/call':
        name = params.get('name')
        arguments = params.get('arguments') or {}
        if name == 'odoo_call_method' and arguments.get('method'):
            name = "odoo_call_method:%s" % arguments['method']
        return name, arguments.get('model')
    if method == 'resources/read':
        return params.get('uri'), None
    if method == 'prompts/get':
        return params.get('name'), (params.get('arguments') or {}).get('model')
    return None, None


def _first_text(result):
    for item in result.get('content') or []:
        if item.get('type') == 'text':
            return item.get('text')
    return None


class MCPController(http.Controller):

    @http.route('/mcp', type='http', auth='public', methods=['POST'], csrf=False, save_session=False)
    def mcp_endpoint(self, **kwargs):
        env = request.env
        icp = env['ir.config_parameter'].sudo()
        timeout_ms = int(icp.get_param('mcp_server.query_timeout_ms', 8000))
        env.cr.execute("SET LOCAL statement_timeout = %s" % int(timeout_ms))

        try:
            security.validate_origin(env, request.httprequest)
        except security.OriginError as exc:
            return request.make_json_response({'error': str(exc)}, status=403)

        apikey_id, user_id = security.authenticate(env, request.httprequest)
        if not user_id:
            base_url = request.httprequest.url_root.rstrip('/')
            www_authenticate = 'Bearer realm="odoo-mcp", resource_metadata="%s"' % (
                security.resource_metadata_url(base_url))
            return request.make_json_response(
                {'error': 'Unauthorized: missing or invalid Bearer token for the "mcp" scope'},
                status=401, headers=[('WWW-Authenticate', www_authenticate)])

        if not security.check_rate_limit(env, apikey_id):
            return request.make_json_response(
                jsonrpc.error(None, jsonrpc.RATE_LIMITED, "Rate limit exceeded"), status=429)

        try:
            body = json.loads(request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            return request.make_json_response(
                jsonrpc.error(None, jsonrpc.PARSE_ERROR, "Invalid JSON"), status=400)
        if not isinstance(body, dict) or 'method' not in body:
            return request.make_json_response(
                jsonrpc.error(body.get('id') if isinstance(body, dict) else None,
                               jsonrpc.INVALID_REQUEST, "Invalid JSON-RPC request"), status=400)

        request_id = body.get('id')
        method = body.get('method')
        params = body.get('params') or {}

        start = time.time()
        target = model_name = error_message = None
        is_error = False
        http_status = 200

        try:
            security.validate_headers(request.httprequest, method, params)
            request_meta = meta.parse_request_meta(params)

            handler = DISPATCH.get(method)
            if handler is None:
                raise jsonrpc.McpError(
                    jsonrpc.METHOD_NOT_FOUND, "Method not found: %s" % method, http_status=404)

            call_env = env(user=user_id)
            target, model_name = _extract_target(method, params)
            result = handler(call_env, params, request_meta)
            response_body = jsonrpc.ok(request_id, result)
            if method == 'tools/call' and result.get('isError'):
                is_error = True
                error_message = _first_text(result)
        except jsonrpc.McpError as exc:
            is_error = True
            error_message = exc.message
            http_status = exc.http_status
            response_body = jsonrpc.error(request_id, exc.code, exc.message, exc.data)
        except Exception:
            _logger.exception("Unhandled error in MCP request (method=%s)", method)
            is_error = True
            error_message = "Internal error"
            http_status = 500
            response_body = jsonrpc.error(request_id, jsonrpc.INTERNAL_ERROR, "Internal error")

        duration_ms = int((time.time() - start) * 1000)
        env['mcp.request.log'].sudo()._log(
            apikey_id=apikey_id, user_id=user_id, method=method or '', target=target,
            model_name=model_name, duration_ms=duration_ms, is_error=is_error,
            error_message=error_message,
            request_id=str(request_id) if request_id is not None else None,
            ip=request.httprequest.remote_addr,
        )
        return request.make_json_response(response_body, status=http_status)
