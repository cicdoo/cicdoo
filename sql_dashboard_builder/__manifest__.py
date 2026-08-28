{
    'name': "SQL Dashboard Builder",
    'summary': "Drag-and-drop SQL report and multi-dashboard builder with sharable snapshots",
    'description': """
Build reports on any model with a Pivot-style drag-and-drop field builder
(Rows / Columns / Measures / Filters), or write raw read-only SQL SELECTs if
you belong to the SQL Report Manager group. Arrange report widgets (table,
KPI, bar, line, pie, and D3.js bar/treemap) on multi-column dashboards by
dragging them around, and publish a frozen, token-protected public snapshot
link that never re-executes live SQL for anonymous visitors.
    """,
    'author': "Barameg",
    'category': 'Reporting',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['base', 'web'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'security/ir_rule.xml',
        'data/ir_config_parameter_data.xml',
        'views/sql_report_query_views.xml',
        'views/sql_dashboard_views.xml',
        'views/sql_dashboard_share_views.xml',
        'views/menu_views.xml',
        'views/templates.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'sql_dashboard_builder/static/src/dashboard/**/*',
            'sql_dashboard_builder/static/src/query_builder/**/*',
        ],
        'web.assets_frontend': [
            # Reused, read-only, in the public snapshot page.
            'sql_dashboard_builder/static/src/dashboard/widget_renderer.js',
            'sql_dashboard_builder/static/src/dashboard/widget_renderer.xml',
            'sql_dashboard_builder/static/src/dashboard/dashboard.scss',
            'sql_dashboard_builder/static/src/public_dashboard/**/*',
        ],
        'sql_dashboard_builder.d3_lib': [
            'sql_dashboard_builder/static/lib/d3/d3.v7.min.js',
        ],
    },
    'installable': True,
    'application': True,
}
