from odoo import http
from odoo.http import request
from odoo.addons.web.controllers.home import Home
import logging

_logger = logging.getLogger(__name__)

class ChunkUploadHome(Home):

    @http.route('/web/session/get_session_info', type='json', auth='none')
    def session_info(self, **kwargs):
        result = super().session_info(**kwargs)
        icp = request.env['ir.config_parameter'].sudo()
        try:
            chunk_size_mb = int(icp.get_param('chunk_upload.chunk_size_mb', default=90))
        except (ValueError, TypeError):
            chunk_size_mb = 90
        # Clamp to minimum 1 MB and avoid leaking logs in session info
        result['chunk_upload_chunk_size_mb'] = max(chunk_size_mb, 1)
        return result
