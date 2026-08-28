import json

from odoo import http
from odoo.http import Response, request


class SqlDashboardShareController(http.Controller):

    @http.route(['/sql_dashboard/share/<int:share_id>/<string:token>'],
                type='http', auth='public', website=False)
    def share_portal(self, share_id, token):
        share = request.env['sql.dashboard.share'].sudo().browse(share_id).exists()
        if not share:
            raise request.not_found()
        share._check_share_access(token)
        return request.render('sql_dashboard_builder.public_dashboard_layout', {
            'props': {
                'dataUrl': f"/sql_dashboard/share/{share.id}/{token}/data",
            },
        })

    @http.route(['/sql_dashboard/share/<int:share_id>/<string:token>/data'],
                type='http', auth='public', methods=['GET'])
    def share_data(self, share_id, token):
        share = request.env['sql.dashboard.share'].sudo().browse(share_id).exists()
        if not share:
            raise request.not_found()
        share._check_share_access(token)
        return Response(
            json.dumps(share.snapshot_data or {}),
            content_type='application/json;charset=utf-8',
        )
