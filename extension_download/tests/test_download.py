from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestDownload(HttpCase):

    def test_page_and_download(self):
        Release = self.env['extension.release']
        pub = Release.create({'version': '9.9.9', 'is_published': True, 'package': 'UEsFBgAAAAAAAAAAAAAAAAAAAAAAAA==',
                              'package_filename': 'x.zip'})
        unpub = Release.create({'version': '9.9.8', 'is_published': False, 'package': 'UEsFBgAAAAAAAAAAAAAAAAAAAAAAAA=='})
        self.assertEqual(self.url_open('/odoo-extension').status_code, 200)
        self.assertEqual(self.url_open(f'/odoo-extension/download/{pub.id}').status_code, 200)
        self.assertEqual(self.url_open(f'/odoo-extension/download/{unpub.id}').status_code, 404)
