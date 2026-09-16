from odoo import http
from odoo.http import request
from odoo.addons.web.controllers.session import Session


class ChunkUploadSession(Session):
    """Expose the configured chunk size to the (authenticated) web client.

    This correctly EXTENDS the stock ``/web/session/get_session_info`` route
    (same class, same method, ``@http.route()`` inherits its ``auth='user'``)
    instead of registering a conflicting ``auth='none'`` duplicate. The chunk
    size is only needed by the backend web client, which is authenticated, so
    the route's user-level auth is preserved.
    """

    @http.route()
    def get_session_info(self):
        result = super().get_session_info()
        icp = request.env['ir.config_parameter'].sudo()
        try:
            chunk_size_mb = int(icp.get_param('chunk_upload.chunk_size_mb', default=30))
        except (ValueError, TypeError):
            chunk_size_mb = 30
        result['chunk_upload_chunk_size_mb'] = chunk_size_mb
        return result
