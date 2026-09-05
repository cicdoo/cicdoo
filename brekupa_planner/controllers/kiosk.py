from odoo import http
from odoo.http import request
from werkzeug.exceptions import Forbidden


class BrekupaKioskController(http.Controller):
    """Public, token-protected office TV board. No login: this is a shared
    screen with nobody sitting in front of it, unlike the other 3 screens."""

    @staticmethod
    def _find_snapshot(token):
        snapshots = request.env['brekupa.board.snapshot'].sudo().search([])
        return snapshots.filtered(lambda s: s._check_share_access(token))[:1]

    @http.route('/brekupa/board/<string:token>', type='http', auth='public', website=False)
    def tv_board_page(self, token, **kwargs):
        if not self._find_snapshot(token):
            raise request.not_found()
        return request.render('brekupa_planner.tv_board_page', {
            'props': {'dataUrl': f'/brekupa/board/{token}/data'},
        })

    @http.route('/brekupa/board/<string:token>/data', type='http', auth='public', methods=['GET'])
    def tv_board_data(self, token, **kwargs):
        snapshot = self._find_snapshot(token)
        if not snapshot:
            raise Forbidden()
        payload = {
            'published_at': snapshot.published_at.isoformat() if snapshot.published_at else False,
            'jobs': (snapshot.data or {}).get('tv', []),
        }
        return request.make_json_response(payload)
