from odoo import http
from odoo.exceptions import AccessDenied
from odoo.http import request


class SessionGuard(http.Controller):

    @http.route('/session_guard/reauthenticate', type='http', auth='none', methods=['GET'], sitemap=False)
    def reauthenticate(self, **kw):
        """ Log out and ask for a fresh login (migration of legacy sessions). """
        if request.session.uid:
            request.session.logout(keep_db=True)
        return request.redirect('/web/login?session_guard=1')

    @http.route('/session_guard/signout_everywhere', type='http', auth='user', methods=['POST'], sitemap=False)
    def signout_everywhere(self, password=None, **kw):
        """ Portal "Sign out everywhere": password-confirmed, includes this browser. """
        user = request.env.user
        try:
            user._check_credentials({'type': 'password', 'password': password or ''}, {'interactive': True})
        except AccessDenied:
            return request.redirect('/my/security?session_guard_error=1')
        user._session_guard_revoke_all('manual')
        request.session.logout(keep_db=True)
        return request.redirect('/web/login?session_guard=1')
