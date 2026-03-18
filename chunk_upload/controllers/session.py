from odoo import http
from odoo.http import request
from odoo.addons.web.controllers.home import Home


class ChunkUploadHome(Home):

    @http.route('/web/session/get_session_info', type='jsonrpc', auth='none')
    def session_info(self, **kwargs):
        result = super().session_info(**kwargs)
        icp = request.env['ir.config_parameter'].sudo()
        try:
            chunk_size_mb = int(icp.get_param('chunk_upload.chunk_size_mb', default=90))
        except (ValueError, TypeError):
            chunk_size_mb = 90
        result['chunk_upload_chunk_size_mb'] = chunk_size_mb
        return result
