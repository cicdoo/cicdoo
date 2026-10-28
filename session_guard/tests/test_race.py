from types import SimpleNamespace
from unittest.mock import patch

from odoo.http import SessionExpiredException
from odoo.tests import tagged

from .common import GuardCase


@tagged('post_install', '-at_install', 'session_guard')
class TestRace(GuardCase):
    """ Single connection stand-in for two cursors: the precommit hook
    sees what a concurrent revoke committed. """

    def register(self, user, identifier):
        req = SimpleNamespace(sg_self_revoked=False,
                              _get_current_object=lambda: req)
        fake_request = SimpleNamespace(_get_current_object=lambda: req, env=self.env)
        with patch('odoo.addons.session_guard.models.ir_http.request', fake_request):
            self.env['ir.http']._session_guard_register_precommit(identifier, user.id)

    def test_revoked_session_aborts_commit(self):
        user = self.make_user('sg_race')
        binding = self.make_binding(user)
        self.register(user, binding.session_identifier)
        self.env['session_guard.binding']._terminate([binding.session_identifier], 'test')
        # not assertRaises: it opens a savepoint, whose flush would run the hook early
        try:
            self.env.cr.precommit.run()
        except SessionExpiredException:
            return
        self.fail("the commit of a revoked session must be refused")

    def test_live_session_commits(self):
        user = self.make_user('sg_race_ok')
        binding = self.make_binding(user)
        self.register(user, binding.session_identifier)
        self.env.cr.precommit.run()
