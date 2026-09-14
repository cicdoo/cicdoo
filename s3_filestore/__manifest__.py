{
    'name': "S3 Filestore",
    'summary': "Store and sync attachments to Amazon S3 (or an S3-compatible bucket)",
    'author': "Barameg",
    'category': 'Technical',
    'version': '19.0.1.21.0',
    'license': 'LGPL-3',
    # html_editor for ir.qweb.field.image.load_remote_url/from_html, which
    # models/ir_qweb_fields.py overrides so an editor save resolves a CDN URL
    # back to its attachment instead of re-downloading it through Pillow. It is
    # auto_install with only base/bus/web behind it, so this is not a real
    # footprint change.
    'depends': ['base', 'html_editor'],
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
            's3_filestore/static/src/s3_filestore_dashboard/*.xml',
            's3_filestore/static/src/s3_filestore_dashboard/*.scss',
        ],
    },
    'installable': True,
    'application': False,
    'post_init_hook': 'post_init_hook',
}
