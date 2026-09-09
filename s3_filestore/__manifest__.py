{
    'name': "S3 Filestore",
    'summary': "Store and sync attachments to Amazon S3 (or an S3-compatible bucket)",
    'author': "Barameg",
    'category': 'Technical Settings',
    'version': '18.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['base'],
    'external_dependencies': {
        'python': ['boto3'],
    },
    'data': [
        'security/ir.model.access.csv',
        'wizard/s3_filestore_migrate_wizard_views.xml',
    ],
    'installable': True,
    'application': False,
}
