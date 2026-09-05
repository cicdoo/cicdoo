from odoo import fields, http
from odoo.http import request
from werkzeug.exceptions import Forbidden

from .main import WEEKDAY_LABELS


class BrekupaKioskController(http.Controller):
    """Public, token-protected office TV board. No login: this is a shared
    screen with nobody sitting in front of it, unlike the other 3 screens."""

    @staticmethod
    def _find_snapshot(token):
        snapshots = request.env['brekupa.board.snapshot'].sudo().search([])
        return snapshots.filtered(lambda s: s._check_share_access(token))[:1]

    @staticmethod
    def _group_tv_days(jobs):
        """Server-side equivalent of the deleted OWL TvBoard's days getter:
        group jobs by date, sorted by date then by start time."""
        by_date = {}
        for job in jobs:
            by_date.setdefault(job['date'], []).append(job)
        days = []
        for date in sorted(by_date):
            day_jobs = sorted(by_date[date], key=lambda j: j['start'])
            weekday = fields.Date.from_string(date).weekday() if date else 0
            days.append({'date': date, 'label': WEEKDAY_LABELS[weekday], 'jobs': day_jobs})
        return days

    @http.route('/brekupa/board/<string:token>', type='http', auth='public', website=False)
    def tv_board_page(self, token, **kwargs):
        snapshot = self._find_snapshot(token)
        if not snapshot:
            raise request.not_found()
        jobs = (snapshot.data or {}).get('tv', [])
        return request.render('brekupa_planner.tv_board_page', {
            'days': self._group_tv_days(jobs),
            'published_at': snapshot.published_at,
            'data_url': f'/brekupa/board/{token}/data',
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
