import json
import logging

from odoo import _
from odoo.exceptions import AccessError, UserError, ValidationError

from . import jsonrpc, meta, security

_logger = logging.getLogger(__name__)

# Tool definitions (server/tools "Data Types -> Tool"). Static and hand-written
# so tools/list stays small, deterministic-ordered, and cacheable, instead of
# generating one tool per allow-listed model.
TOOLS = [
    {
        'name': 'odoo_list_models',
        'title': "List Odoo Models",
        'description': "List the Odoo models currently allow-listed for MCP access, "
                        "with their descriptions and which operations are permitted.",
        'inputSchema': {'type': 'object', 'additionalProperties': False},
    },
    {
        'name': 'odoo_fields_get',
        'title': "Get Model Fields",
        'description': "Get field metadata (type, label, required, relation, selection) "
                        "for an allow-listed Odoo model.",
        'inputSchema': {
            'type': 'object',
            'properties': {'model': {'type': 'string'}},
            'required': ['model'],
        },
    },
    {
        'name': 'odoo_search',
        'title': "Search Odoo Records",
        'description': "Search an allow-listed Odoo model with a native Odoo domain "
                        "and return matching records, or just their count.",
        'inputSchema': {
            'type': 'object',
            'properties': {
                'model': {'type': 'string'},
                'domain': {'type': 'array', 'description': "Odoo domain, e.g. [[\"name\",\"ilike\",\"foo\"]]"},
                'fields': {'type': 'array', 'items': {'type': 'string'}},
                'limit': {'type': 'integer'},
                'offset': {'type': 'integer'},
                'order': {'type': 'string'},
                'count_only': {'type': 'boolean'},
            },
            'required': ['model'],
        },
    },
    {
        'name': 'odoo_read',
        'title': "Read Odoo Records",
        'description': "Read field values of specific records of an allow-listed Odoo model, by id.",
        'inputSchema': {
            'type': 'object',
            'properties': {
                'model': {'type': 'string'},
                'ids': {'type': 'array', 'items': {'type': 'integer'}},
                'fields': {'type': 'array', 'items': {'type': 'string'}},
            },
            'required': ['model', 'ids'],
        },
    },
    {
        'name': 'odoo_create',
        'title': "Create Odoo Record",
        'description': "Create a new record on an allow-listed Odoo model.",
        'inputSchema': {
            'type': 'object',
            'properties': {
                'model': {'type': 'string'},
                'values': {'type': 'object'},
            },
            'required': ['model', 'values'],
        },
    },
    {
        'name': 'odoo_write',
        'title': "Update Odoo Records",
        'description': "Update field values on existing records of an allow-listed Odoo model.",
        'inputSchema': {
            'type': 'object',
            'properties': {
                'model': {'type': 'string'},
                'ids': {'type': 'array', 'items': {'type': 'integer'}},
                'values': {'type': 'object'},
            },
            'required': ['model', 'ids', 'values'],
        },
    },
    {
        'name': 'odoo_unlink',
        'title': "Delete Odoo Records",
        'description': "Delete records of an allow-listed Odoo model, by id.",
        'inputSchema': {
            'type': 'object',
            'properties': {
                'model': {'type': 'string'},
                'ids': {'type': 'array', 'items': {'type': 'integer'}},
            },
            'required': ['model', 'ids'],
        },
    },
]


def _get_access(env, model_name):
    access_id = env['mcp.model.access'].sudo()._get(model_name)
    return env['mcp.model.access'].sudo().browse(access_id) if access_id else None


def _require_allowed(access, flag, model_name):
    if not access or not access[flag]:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model_name)


def _str_arg(args, name):
    value = args.get(name)
    if not isinstance(value, str) or not value:
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS, "Missing or invalid required argument: %s" % name, http_status=400)
    return value


def _list_arg(args, name):
    value = args.get(name)
    if not isinstance(value, list):
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS, "Missing or invalid required argument: %s" % name, http_status=400)
    return value


def _dict_arg(args, name):
    value = args.get(name)
    if not isinstance(value, dict):
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS, "Missing or invalid required argument: %s" % name, http_status=400)
    return value


def _visible_fields(env, model, requested, allow_binary):
    field_types = env[model].fields_get(requested or None, attributes=['type'])
    names = [f for f in requested if f in field_types] if requested else list(field_types.keys())
    if not allow_binary:
        names = [f for f in names if field_types[f]['type'] != 'binary']
    return names


def _text_result(text, structured=None, is_error=False):
    result = {'content': [{'type': 'text', 'text': text}], 'isError': is_error}
    if structured is not None:
        result['structuredContent'] = structured
    return result


def _json_result(data):
    return _text_result(json.dumps(data, ensure_ascii=False, default=str), structured=data)


def _error_result(message):
    return _text_result(message, is_error=True)


def _tool_odoo_list_models(env, args):
    accesses = env['mcp.model.access'].sudo().search([])
    items = [{
        'model': a.model_name,
        'description': a.description or a.model_id.name,
        'allow_search': a.allow_search,
        'allow_read': a.allow_read,
        'allow_create': a.allow_create,
        'allow_write': a.allow_write,
        'allow_unlink': a.allow_unlink,
        'allow_as_resource': a.allow_as_resource,
    } for a in accesses if any((a.allow_search, a.allow_read, a.allow_create,
                                 a.allow_write, a.allow_unlink, a.allow_as_resource))]
    return _json_result(items)


def _tool_odoo_fields_get(env, args):
    model = _str_arg(args, 'model')
    access = _get_access(env, model)
    if not access:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model)
    fields_data = env[model].fields_get(attributes=['string', 'type', 'required', 'relation', 'selection'])
    return _json_result(fields_data)


def _tool_odoo_search(env, args):
    model = _str_arg(args, 'model')
    access = _get_access(env, model)
    _require_allowed(access, 'allow_search', model)

    domain = security.validate_domain(args.get('domain')) + access._get_extra_domain()
    Model = env[model]

    if args.get('count_only'):
        return _json_result({'count': Model.search_count(domain)})

    limit = min(int(args.get('limit') or access.max_records), access.max_records)
    offset = int(args.get('offset') or 0)
    order = args.get('order') or False
    requested_fields = args.get('fields')
    fields = _visible_fields(env, model, requested_fields, access.allow_binary_fields)
    rows = Model.search_read(domain, fields=fields, limit=limit, offset=offset, order=order)
    return _json_result(rows)


def _tool_odoo_read(env, args):
    model = _str_arg(args, 'model')
    ids = _list_arg(args, 'ids')
    access = _get_access(env, model)
    _require_allowed(access, 'allow_read', model)
    fields = _visible_fields(env, model, args.get('fields'), access.allow_binary_fields)
    rows = env[model].browse(ids).read(fields)
    return _json_result(rows)


def _tool_odoo_create(env, args):
    model = _str_arg(args, 'model')
    values = _dict_arg(args, 'values')
    access = _get_access(env, model)
    _require_allowed(access, 'allow_create', model)
    record = env[model].create(values)
    return _json_result({'id': record.id})


def _tool_odoo_write(env, args):
    model = _str_arg(args, 'model')
    ids = _list_arg(args, 'ids')
    values = _dict_arg(args, 'values')
    access = _get_access(env, model)
    _require_allowed(access, 'allow_write', model)
    env[model].browse(ids).write(values)
    return _json_result({'updated': len(ids)})


def _tool_odoo_unlink(env, args):
    model = _str_arg(args, 'model')
    ids = _list_arg(args, 'ids')
    access = _get_access(env, model)
    _require_allowed(access, 'allow_unlink', model)
    env[model].browse(ids).unlink()
    return _json_result({'deleted': len(ids)})


TOOL_HANDLERS = {
    'odoo_list_models': _tool_odoo_list_models,
    'odoo_fields_get': _tool_odoo_fields_get,
    'odoo_search': _tool_odoo_search,
    'odoo_read': _tool_odoo_read,
    'odoo_create': _tool_odoo_create,
    'odoo_write': _tool_odoo_write,
    'odoo_unlink': _tool_odoo_unlink,
}


def handle_tools_list(env, params, request_meta):
    return {
        'resultType': 'complete',
        'tools': TOOLS,
        'ttlMs': 300000,
        'cacheScope': 'public',
        '_meta': meta.build_response_meta(),
    }


def handle_tools_call(env, params, request_meta):
    name = params.get('name')
    if not isinstance(name, str) or name not in TOOL_HANDLERS:
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "Unknown tool: %s" % name, http_status=400)

    arguments = params.get('arguments')
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "arguments must be an object", http_status=400)

    try:
        result = TOOL_HANDLERS[name](env, arguments)
    except jsonrpc.McpError:
        raise
    except (AccessError, UserError, ValidationError) as exc:
        result = _error_result(str(exc))
    except Exception:
        _logger.exception("MCP tool %s failed", name)
        result = _error_result("Internal error while executing tool '%s'." % name)

    result['resultType'] = 'complete'
    result['_meta'] = meta.build_response_meta()
    return result
