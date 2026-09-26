{
    'name': "SolidWorks BOM Import",
    'summary': "Import part dimensions and BOM structure exported from SolidWorks",
    'description': """
Import a Bill of Materials table exported from SolidWorks (CSV/XLSX) to
update existing products' dimensions, weight and material, and to
create/update their Manufacturing BOM (mrp.bom) structure.

This is a file-based integration: export the SolidWorks BOM table
(Insert > Tables > Bill of Materials) with the columns documented in the
README, then upload the file here.
    """,
    'author': "Barameg",
    'category': 'Manufacturing',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['mrp'],
    'external_dependencies': {'python': ['openpyxl']},
    'data': [
        'security/ir.model.access.csv',
        'views/solidworks_import_batch_views.xml',
        'views/product_template_views.xml',
        'views/menu_views.xml',
    ],
    'installable': True,
    'application': False,
}
