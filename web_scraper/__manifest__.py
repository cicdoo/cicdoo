{
    'name': "Web Scraper",
    'summary': "Recursively crawl a domain and store its HTML/text pages, with run progress tracking",
    'description': """
Give it a start URL and it recursively fetches every same-domain page it can
find, keeping only HTML/plain-text responses (assets like images, CSS, JS,
fonts, PDFs, etc. are skipped). Each run tracks its queue of pages and their
state (pending/fetched/failed/skipped), so progress can be checked at any
time by (re)opening the run.
    """,
    'author': "Barameg",
    'category': 'Tools',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['base'],
    'external_dependencies': {
        'python': ['requests', 'beautifulsoup4', 'lxml'],
    },
    'data': [
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/web_scraper_page_views.xml',
        'views/web_scraper_run_views.xml',
        'views/menu_views.xml',
    ],
    'installable': True,
    'application': False,
}
