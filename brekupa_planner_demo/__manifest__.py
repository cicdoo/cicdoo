{
    'name': "Brekupa Planner Demo Data",
    'summary': "Sample jobs, engineers and equipment for walking through the Brekupa Planner concept",
    'description': """
Thin data-only module (mirrors sql_dashboard_builder_demo) so the Brekupa
Planner concept can be clicked through - planning board, engineer app,
warehouse board, TV board - without touching production data.
    """,
    'author': "Barameg",
    'category': 'Services/Field Service',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['brekupa_planner'],
    'data': [
        'demo/demo.xml',
    ],
    'installable': True,
    'application': False,
    'post_init_hook': 'post_init_hook',
}
