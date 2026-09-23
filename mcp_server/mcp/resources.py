import json
import re

from odoo.exceptions import AccessError

from . import jsonrpc, meta
from .tools import _get_access, _visible_fields

TEMPLATE_URI = 'odoo://{model}/{id}'
_TEMPLATE_RE = re.compile(r'^odoo://(?P<model>[a-zA-Z0-9_.]+)/(?P<id>\d+)$')

STATIC_RESOURCES = [
    {
        'uri': 'odoo://res.company/current',
        'name': 'current_company',
        'title': "Current Company",
        'description': "The company of the authenticated user.",
        'mimeType': 'application/json',
    },
    {
        'uri': 'odoo://res.users/me',
        'name': 'current_user',
        'title': "Current User",
        'description': "The authenticated MCP user.",
        'mimeType': 'application/json',
    },
    {
        'uri': 'odoo://ir.model/exposed',
        'name': 'exposed_models',
        'title': "Exposed Models",
        'description': "Models currently allow-listed for MCP access (same data as odoo_list_models).",
        'mimeType': 'application/json',
    },
]

RESOURCE_TEMPLATES = [
    {
        'uriTemplate': TEMPLATE_URI,
        'name': 'odoo_record',
        'title': "Odoo Record",
        'description': "A single record of an allow-listed Odoo model, by id.",
        'mimeType': 'application/json',
    },
]


def _json_content(uri, data):
    return {'uri': uri, 'mimeType': 'application/json', 'text': json.dumps(data, ensure_ascii=False, default=str)}


def _not_found(uri):
    return jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "Resource not found", http_status=400, data={'uri': uri})


def handle_resources_list(env, params, request_meta):
    return {
        'resultType': 'complete',
        'resources': STATIC_RESOURCES,
        'ttlMs': 300000,
        'cacheScope': 'public',
        '_meta': meta.build_response_meta(),
    }


def handle_resources_templates_list(env, params, request_meta):
    return {
        'resultType': 'complete',
        'resourceTemplates': RESOURCE_TEMPLATES,
        'ttlMs': 300000,
        'cacheScope': 'public',
        '_meta': meta.build_response_meta(),
    }


def handle_resources_read(env, params, request_meta):
    uri = params.get('uri')
    if not isinstance(uri, str) or not uri:
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "Missing required argument: uri", http_status=400)

    if uri == 'odoo://res.company/current':
        company = env.company
        contents = [_json_content(uri, {
            'id': company.id, 'name': company.name, 'currency': company.currency_id.name,
        })]
        return _read_result(contents, ttl=60000, scope='private')

    if uri == 'odoo://res.users/me':
        user = env.user
        contents = [_json_content(uri, {
            'id': user.id, 'name': user.name, 'login': user.login, 'email': user.email,
        })]
        return _read_result(contents, ttl=60000, scope='private')

    if uri == 'odoo://ir.model/exposed':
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
        return _read_result([_json_content(uri, items)], ttl=300000, scope='public')

    match = _TEMPLATE_RE.match(uri)
    if not match:
        raise _not_found(uri)

    model = match.group('model')
    record_id = int(match.group('id'))
    access = _get_access(env, model)
    if not access or not access.allow_as_resource:
        raise _not_found(uri)

    try:
        record = env[model].browse(record_id)
        if not record.exists():
            raise _not_found(uri)
        fields = _visible_fields(env, model, None, access.allow_binary_fields)
        data = record.read(fields)[0]
    except AccessError as exc:
        raise _not_found(uri) from exc

    return _read_result([_json_content(uri, data)], ttl=30000, scope='private')


def _read_result(contents, ttl, scope):
    return {
        'resultType': 'complete',
        'contents': contents,
        'ttlMs': ttl,
        'cacheScope': scope,
        '_meta': meta.build_response_meta(),
    }
