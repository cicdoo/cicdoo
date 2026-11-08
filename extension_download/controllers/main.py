from odoo import http
from odoo.http import request


class ExtensionDownload(http.Controller):

    def _published(self):
        return request.env['extension.release'].sudo().search([('is_published', '=', True)])

    @http.route('/odoo-extension', type='http', auth='public', website=True, sitemap=True)
    def page(self, **kw):
        releases = self._published()
        store_url = request.env['ir.config_parameter'].sudo().get_str(
            'extension_download.chrome_web_store_url', '')
        return request.render('extension_download.page', {
            'releases': releases,
            'latest': releases[:1],
            'store_url': store_url,
        })

    @http.route('/odoo-extension/download/<int:release_id>', type='http', auth='public', website=True)
    def download(self, release_id, **kw):
        release = request.env['extension.release'].sudo().browse(release_id)
        if not release.exists() or not release.is_published or not release.package:
            return request.not_found()
        stream = request.env['ir.binary']._get_stream_from(
            release, 'package', filename=release.package_filename or f'odoo_connect_extension-{release.version}.zip',
            mimetype='application/zip')
        return stream.get_response(as_attachment=True)
