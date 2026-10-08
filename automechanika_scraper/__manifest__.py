{
    'name': "Automechanika Scraper",
    'summary': "Scrape exhibitor data from the Automechanika Dubai exhibitor list",
    'description': """
Reads the exhibitor list of an Automechanika (Messe Frankfurt) exhibitor
search page through the JSON search API used by the page itself, and enriches
each exhibitor with the data of its detail page (JSON-LD). Exhibitors are
stored in their own model and upserted by their rewrite id.
    """,
    'author': "Barameg",
    'category': 'Tools',
    'version': '18.0.1.1.0',
    'license': 'LGPL-3',
    'depends': ['base'],
    'external_dependencies': {
        'python': ['requests', 'bs4', 'lxml'],
    },
    'data': [
        'security/ir.model.access.csv',
        'data/automechanika_run_data.xml',
        'views/automechanika_exhibitor_views.xml',
        'views/automechanika_run_views.xml',
        'views/menu_views.xml',
    ],
    'installable': True,
    'application': False,
}
