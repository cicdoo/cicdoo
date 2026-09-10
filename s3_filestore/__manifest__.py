{
    'name': "S3 Filestore",
    'summary': "Store and sync attachments to Amazon S3 (or an S3-compatible bucket)",
    'author': "Barameg",
    'category': 'Technical',
    'version': '19.0.1.2.0',
    'license': 'LGPL-3',
    'depends': ['base'],
    'external_dependencies': {
        'python': ['boto3'],
    },
    'data': [
        'data/ir_cron_data.xml',
        'views/res_config_settings_views.xml',
        'views/s3_filestore_dashboard_actions.xml',
    ],
    'assets': {
        'web.assets_backend': [
            's3_filestore/static/src/s3_filestore_dashboard/*.js',
            's3_filestore/static/src/s3_filestore_dashboard/*.xml',
            's3_filestore/static/src/s3_filestore_dashboard/*.scss',
        ],
    },
    'installable': True,
    'application': False,
}
