import json

from odoo.exceptions import AccessError

from . import jsonrpc, meta
from .tools import _get_access, _visible_fields

PROMPTS = [
    {
        'name': 'summarize_record',
        'title': "Summarize Record",
        'description': "Summarize a single Odoo record in plain language.",
        'arguments': [
            {'name': 'model', 'description': "Allow-listed model, e.g. res.partner", 'required': True},
            {'name': 'id', 'description': "Record id", 'required': True},
        ],
    },
    {
        'name': 'draft_email_reply',
        'title': "Draft Email Reply",
        'description': "Draft a reply email for an Odoo record that supports message threads (mail.thread).",
        'arguments': [
            {'name': 'model', 'description': "Allow-listed mail.thread model", 'required': True},
            {'name': 'id', 'description': "Record id", 'required': True},
        ],
    },
]

_NAMES = {p['name'] for p in PROMPTS}


def handle_prompts_list(env, params, request_meta):
    return {
        'resultType': 'complete',
        'prompts': PROMPTS,
        'ttlMs': 600000,
        'cacheScope': 'public',
        '_meta': meta.build_response_meta(),
    }


def handle_prompts_get(env, params, request_meta):
    name = params.get('name')
    if name not in _NAMES:
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "Unknown prompt: %s" % name, http_status=400)

    arguments = params.get('arguments') or {}
    model = arguments.get('model')
    raw_id = arguments.get('id')
    if not model or raw_id in (None, ''):
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS, "Missing required arguments: model, id", http_status=400)
    try:
        record_id = int(raw_id)
    except (TypeError, ValueError):
        raise jsonrpc.McpError(jsonrpc.INVALID_PARAMS, "id must be an integer", http_status=400)

    access = _get_access(env, model)
    if not access or not access.allow_read:
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS,
            "Model '%s' is not allowed for this MCP operation." % model, http_status=400)

    if name == 'draft_email_reply' and not hasattr(env[model], 'message_post'):
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS,
            "Model '%s' does not support message threads (mail.thread)." % model, http_status=400)

    try:
        fields = _visible_fields(env, model, None, access.allow_binary_fields)
        record = env[model].browse(record_id)
        if not record.exists():
            raise jsonrpc.McpError(
                jsonrpc.INVALID_PARAMS, "Record not found: %s,%s" % (model, record_id), http_status=400)
        data = record.read(fields)[0]
    except AccessError as exc:
        raise jsonrpc.McpError(
            jsonrpc.INVALID_PARAMS, "Record not found: %s,%s" % (model, record_id), http_status=400) from exc

    payload = json.dumps(data, ensure_ascii=False, default=str)
    if name == 'summarize_record':
        description = "Summarize an Odoo record"
        text = "Summarize this %s record in plain language:\n\n%s" % (model, payload)
    else:
        description = "Draft an email reply"
        text = (
            "Draft a polite, professional email reply for this %s record. "
            "Use the record's data below as context:\n\n%s" % (model, payload)
        )

    return {
        'resultType': 'complete',
        'description': description,
        'messages': [{'role': 'user', 'content': {'type': 'text', 'text': text}}],
        '_meta': meta.build_response_meta(),
    }
