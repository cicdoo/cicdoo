import json
import logging

from odoo import _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.models import BaseModel

from . import jsonrpc, meta, security

_logger = logging.getLogger(__name__)

# Hard-coded, not overridable by any admin configuration: CRUD primitives and
# anything that could bypass a model's own field-stripping/domain logic must
# keep going through the dedicated tools above, never through odoo_call_method.
_DENYLIST_METHODS = {
    'create', 'write', 'unlink', 'read', 'search', 'search_read', 'search_count',
    'fields_get', 'sudo', 'with_user', 'with_company', 'with_context',
    'check_access_rights', 'check_access_rule', 'check_field_access_rights',
    'export_data', 'load',
}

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
                        "for an allow-listed Odoo model. Set expand_relations to also see "
                        "the field metadata of one2many/many2many/many2one comodels, e.g. "
                        "to discover the shape of order lines before writing them.",
        'inputSchema': {
            'type': 'object',
            'properties': {
                'model': {'type': 'string'},
                'expand_relations': {'type': 'boolean'},
            },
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
        'description': "Create a new record on an allow-listed Odoo model. For one2many/"
                        "many2many fields (e.g. order lines), values use Odoo's command-tuple "
                        "JSON form: [0,0,{values}] create, [1,id,{values}] update, [2,id] "
                        "delete, [3,id] unlink, [4,id] link, [5] clear, [6,0,[ids]] set. Use "
                        "odoo_fields_get with expand_relations=true to discover line fields.",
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
        'description': "Update field values on existing records of an allow-listed Odoo model. "
                        "For one2many/many2many fields (e.g. order lines), values use Odoo's "
                        "command-tuple JSON form: [0,0,{values}] create, [1,id,{values}] "
                        "update, [2,id] delete, [3,id] unlink, [4,id] link, [5] clear, "
                        "[6,0,[ids]] set. Use odoo_fields_get with expand_relations=true to "
                        "discover line fields.",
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
    {
        'name': 'odoo_call_method',
        'title': "Call Odoo Model Method",
        'description': "Invoke a specific, administrator-allow-listed custom method (e.g. a "
                        "workflow action) on an allow-listed Odoo model, by record ids or on "
                        "the model itself. Generic CRUD must use the dedicated tools instead.",
        'inputSchema': {
            'type': 'object',
            'properties': {
                'model': {'type': 'string'},
                'method': {'type': 'string'},
                'ids': {'type': 'array', 'items': {'type': 'integer'}},
                'args': {'type': 'array'},
                'kwargs': {'type': 'object'},
            },
            'required': ['model', 'method'],
        },
    },
]


_ACCESS_FLAGS = (
    'allow_search', 'allow_read', 'allow_create', 'allow_write', 'allow_unlink',
    'allow_as_resource', 'allow_binary_fields', 'allow_call_method',
)


def _get_access(env, model_name, flag=None):
    """Resolve the access row that applies to the current user for a model.
    With no flag, returns the effective row with the largest max_records
    (informational). With a flag, only considers rows granting it, so the
    call is authorized by, and limited/domain-scoped by, that specific row."""
    rows = env['mcp.model.access']._effective_rows(model_name)
    if flag:
        rows = rows.filtered(lambda a: a[flag])
    return rows.sorted('max_records', reverse=True)[:1] or None


def _union_flags(rows):
    """Any() per boolean access flag across a recordset of access rows —
    used for informational listings, never to authorize a specific call."""
    return {flag: any(rows.mapped(flag)) for flag in _ACCESS_FLAGS}


def _serialize_method_result(value):
    if isinstance(value, BaseModel):
        return {'ids': value.ids}
    if value is None or isinstance(value, (bool, int, float, str, list, dict)):
        return value
    return str(value)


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


def list_exposed_models(env):
    """Group-aware listing of allow-listed models: for each model, the union
    of what any access row effective for the current user grants. Shared by
    the odoo_list_models tool and the odoo://ir.model/exposed resource so
    both stay consistent."""
    model_names = env['mcp.model.access'].sudo().search([]).mapped('model_name')
    items = []
    for model_name in dict.fromkeys(model_names):
        rows = env['mcp.model.access']._effective_rows(model_name)
        if not rows:
            continue
        flags = _union_flags(rows)
        if not any(flags[f] for f in (
                'allow_search', 'allow_read', 'allow_create', 'allow_write',
                'allow_unlink', 'allow_as_resource')):
            continue
        description = next((r.description for r in rows if r.description), False) or rows[:1].model_id.name
        items.append({
            'model': model_name,
            'description': description,
            'allow_search': flags['allow_search'],
            'allow_read': flags['allow_read'],
            'allow_create': flags['allow_create'],
            'allow_write': flags['allow_write'],
            'allow_unlink': flags['allow_unlink'],
            'allow_as_resource': flags['allow_as_resource'],
            'allow_call_method': flags['allow_call_method'],
            'callable_methods': sorted(rows.method_ids.mapped('method_name')),
        })
    return items


def _tool_odoo_list_models(env, args):
    return _json_result(list_exposed_models(env))


def _tool_odoo_fields_get(env, args):
    model = _str_arg(args, 'model')
    access = _get_access(env, model)
    if not access:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model)
    attributes = ['string', 'type', 'required', 'relation', 'selection', 'relation_field']
    fields_data = env[model].fields_get(attributes=attributes)
    if args.get('expand_relations'):
        for fname, finfo in fields_data.items():
            relation = finfo.get('relation')
            if finfo.get('type') in ('one2many', 'many2many', 'many2one') and relation:
                finfo['relation_fields'] = env[relation].fields_get(
                    attributes=['string', 'type', 'required', 'relation', 'selection'])
    return _json_result(fields_data)


def _tool_odoo_search(env, args):
    model = _str_arg(args, 'model')
    access = _get_access(env, model, flag='allow_search')
    if not access:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model)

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
    access = _get_access(env, model, flag='allow_read')
    if not access:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model)
    fields = _visible_fields(env, model, args.get('fields'), access.allow_binary_fields)
    rows = env[model].browse(ids).read(fields)
    return _json_result(rows)


def _tool_odoo_create(env, args):
    model = _str_arg(args, 'model')
    values = _dict_arg(args, 'values')
    access = _get_access(env, model, flag='allow_create')
    if not access:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model)
    record = env[model].create(values)
    return _json_result({'id': record.id})


def _tool_odoo_write(env, args):
    model = _str_arg(args, 'model')
    ids = _list_arg(args, 'ids')
    values = _dict_arg(args, 'values')
    access = _get_access(env, model, flag='allow_write')
    if not access:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model)
    env[model].browse(ids).write(values)
    return _json_result({'updated': len(ids)})


def _tool_odoo_unlink(env, args):
    model = _str_arg(args, 'model')
    ids = _list_arg(args, 'ids')
    access = _get_access(env, model, flag='allow_unlink')
    if not access:
        raise AccessError(_("Model '%s' is not allowed for this MCP operation.") % model)
    env[model].browse(ids).unlink()
    return _json_result({'deleted': len(ids)})


def _tool_odoo_call_method(env, args):
    model = _str_arg(args, 'model')
    method_name = _str_arg(args, 'method')
    if method_name.startswith('_') or method_name in _DENYLIST_METHODS:
        raise AccessError(_("Method '%s' cannot be called through MCP.") % method_name)

    access = _get_access(env, model, flag='allow_call_method')
    if not access or method_name not in access.method_ids.mapped('method_name'):
        raise AccessError(_("Method '%s' is not allow-listed for model '%s'.") % (method_name, model))

    ids = args.get('ids') or []
    if not isinstance(ids, list):
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "ids must be a list", http_status=400)
    if len(ids) > access.max_records:
        raise AccessError(_("Too many ids for a single method call."))

    call_args = args.get('args') or []
    call_kwargs = args.get('kwargs') or {}
    if not isinstance(call_args, list) or not isinstance(call_kwargs, dict):
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS, "args must be a list and kwargs an object", http_status=400)

    target = env[model].browse(ids) if ids else env[model]
    if ids and not target.exists():
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "One or more ids do not exist", http_status=400)

    result = getattr(target, method_name)(*call_args, **call_kwargs)
    return _json_result(_serialize_method_result(result))


TOOL_HANDLERS = {
    'odoo_list_models': _tool_odoo_list_models,
    'odoo_fields_get': _tool_odoo_fields_get,
    'odoo_search': _tool_odoo_search,
    'odoo_read': _tool_odoo_read,
    'odoo_create': _tool_odoo_create,
    'odoo_write': _tool_odoo_write,
    'odoo_unlink': _tool_odoo_unlink,
    'odoo_call_method': _tool_odoo_call_method,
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
