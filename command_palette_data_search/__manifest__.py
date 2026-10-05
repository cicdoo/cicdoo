{
    "name": "Command Palette Data Search",
    "version": "19.0.1.0.0",
    "category": "Hidden/Tools",
    "summary": "Search records from the command palette with the # prefix",
    "license": "LGPL-3",
    "depends": ["web"],
    "data": [
        "security/ir.model.access.csv",
        "views/command_palette_search_model_views.xml",
    ],
    "post_init_hook": "post_init_hook",
    "assets": {
        "web.assets_backend": [
            "command_palette_data_search/static/src/**/*",
        ],
        "web.assets_tests": [
            "command_palette_data_search/static/tests/tours/*",
        ],
    },
    "installable": True,
    "application": False,
}
