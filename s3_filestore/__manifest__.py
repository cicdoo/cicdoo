{
    'name': "S3 Filestore",
    'summary': "Store and sync attachments to Amazon S3 (or an S3-compatible bucket)",
    'author': "Barameg",
    'category': 'Technical',
    'version': '18.0.6.2.1',
    'license': 'LGPL-3',
    # web_editor for ir.qweb.field.image.load_remote_url/from_html, which
    # models/ir_qweb_fields.py overrides so an editor save resolves a CDN URL
    # back to its attachment instead of re-downloading it through Pillow. Real
    # 19.0 depends on html_editor instead, but on this 18.0 checkout that
    # class is defined in web_editor, not html_editor (which has no
    # qweb-fields override at all) -- depend on the module that actually
    # defines it.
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
            's3_filestore/static/src/s3_filestore_dashboard/*.xml',
            's3_filestore/static/src/s3_filestore_dashboard/*.scss',
        ],
    },
    'installable': True,
    'application': False,
    'post_init_hook': 'post_init_hook',
}
