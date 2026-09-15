{
    'name': "S3 Filestore",
    'summary': "Store and sync attachments to Amazon S3 (or an S3-compatible bucket)",
    'author': "Barameg",
    'category': 'Technical',
    'version': '15.0.1.0.0',
    'license': 'LGPL-3',
    'depends': ['base', 'web_editor'],
    'external_dependencies': {
        'python': ['boto3'],
    },
    'data': [
        'data/ir_cron_data.xml',
        'views/s3_filestore_dashboard_actions.xml',
        'views/res_config_settings_views.xml',
        'views/ir_attachment_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            's3_filestore/static/src/s3_filestore_dashboard/*.js',
            's3_filestore/static/src/s3_filestore_dashboard/*.scss',
        ],
        'web.assets_qweb': [
            's3_filestore/static/src/s3_filestore_dashboard/*.xml',
        ],
    },
    'installable': True,
    'application': False,
    'post_init_hook': 'post_init_hook',
}
