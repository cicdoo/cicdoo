from odoo.exceptions import AccessError

from . import jsonrpc, meta
from .resources import TEMPLATE_URI
from .tools import _get_access


def handle_completion_complete(env, params, request_meta):
    """Only the resource template's 'id' argument is completable, via
    name_search on the model already resolved in context.arguments."""
    ref = params.get('ref') or {}
    argument = params.get('argument') or {}

    if ref.get('type') != 'ref/resource' or ref.get('uri') != TEMPLATE_URI:
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "Unknown completion reference", http_status=400)

    if argument.get('name') != 'id':
        return _result([])

    model = ((params.get('context') or {}).get('arguments') or {}).get('model')
    if not model:
        return _result([])

    access = _get_access(env, model)
    if not access or not access.allow_as_resource:
        return _result([])

    value = argument.get('value') or ''
    try:
        matches = env[model].name_search(value, limit=100)
    except AccessError:
        return _result([])

    values = [str(rec_id) for rec_id, _label in matches]
    return _result(values, total=len(values))


def _result(values, total=None, has_more=False):
    completion = {'values': values[:100], 'hasMore': has_more}
    if total is not None:
        completion['total'] = total
    return {
        'resultType': 'complete',
        'completion': completion,
        '_meta': meta.build_response_meta(),
    }
