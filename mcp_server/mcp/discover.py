from . import meta

CAPABILITIES = {
    'tools': {'listChanged': False},
    'resources': {'listChanged': False},
    'prompts': {'listChanged': False},
    'completions': {},
}

INSTRUCTIONS = (
    "This server exposes Odoo data. Call odoo_list_models first to see which "
    "models an administrator has allow-listed and which operations are "
    "permitted on each; all other tools operate on that allow-listed set."
)


def handle_discover(env, params, request_meta):
    return {
        'resultType': 'complete',
        'supportedVersions': [meta.SUPPORTED_VERSION],
        'capabilities': CAPABILITIES,
        'instructions': INSTRUCTIONS,
        'ttlMs': 3600000,
        'cacheScope': 'public',
        '_meta': meta.build_response_meta(),
    }
