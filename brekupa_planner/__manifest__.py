{
    'name': "Brekupa Planner",
    'summary': "Mobile-first planning, engineer, warehouse and TV boards for Brekupa service/project jobs",
    'description': """
Concept app for Brekupa: a mobile-first external web application (planner
board, engineer app, warehouse board, TV board) built as an Odoo module
instead of Power Apps.

Screens:
  /brekupa/planner        - shared service/project planning board (Rick, Ruth, admin, dispatchers)
  /brekupa/engineer       - "my jobs today" mobile app for field engineers
  /brekupa/warehouse      - pick list for the warehouse, no customer data
  /brekupa/board/<token>  - public, token-protected office TV board

Warehouse and TV boards only ever show a snapshot frozen by the planner's
"Publish" action, so stock is never pulled against a schedule that is still
being reshuffled.
    """,
    'author': "Barameg",
    'category': 'Services/Field Service',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['base', 'web'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'security/ir_rule.xml',
        'data/sequence_data.xml',
        'views/brekupa_job_views.xml',
        'views/brekupa_board_snapshot_views.xml',
        'views/menu_views.xml',
        'views/templates.xml',
    ],
    'assets': {
        'web.assets_frontend': [
            'brekupa_planner/static/src/common/**/*',
            'brekupa_planner/static/src/planner_board/**/*',
            'brekupa_planner/static/src/engineer_app/**/*',
            'brekupa_planner/static/src/warehouse_board/**/*',
            'brekupa_planner/static/src/tv_board/**/*',
        ],
    },
    'installable': True,
    'application': True,
}
