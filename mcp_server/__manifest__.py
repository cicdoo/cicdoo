{
    'name': "MCP Server",
    'summary': "Model Context Protocol (2026-07-28) server exposing allow-listed Odoo models to LLM clients",
    'description': """
Implements a Streamable HTTP MCP server (protocol revision 2026-07-28) at
POST /mcp. Any model an administrator explicitly allow-lists in "MCP Server >
Model Access" becomes reachable through a fixed set of generic ORM tools
(search/read/create/write/unlink/fields_get), one2many/many2many line editing
via Odoo's own command-tuple format, invocation of specific administrator
allow-listed custom model methods (e.g. workflow actions) via odoo_call_method,
and an odoo://{model}/{id} resource template. Access is gated per-model, with
optional group-scoped access templates ("MCP Server > Access Templates") to
grant different res.groups different permissions on the same model, and is
always executed under the calling user's own Odoo access rights via a
dedicated 'mcp' scoped API key.
    """,
    'author': "Barameg",
    'category': 'Tools',
    'version': '18.0.1.2.0',
    'license': 'LGPL-3',
    'depends': ['base', 'web'],
    'data': [
        'security/mcp_server_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'wizard/mcp_api_key_wizard_views.xml',
        'views/mcp_model_access_views.xml',
        'views/mcp_access_template_views.xml',
        'views/mcp_request_log_views.xml',
        'views/mcp_oauth_client_views.xml',
        'views/oauth_templates.xml',
        'views/menu_views.xml',
    ],
    'installable': True,
    'application': False,
    'post_init_hook': 'post_init_seed_model_access',
}
