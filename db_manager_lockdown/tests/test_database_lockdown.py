# -*- coding: utf-8 -*-
from unittest.mock import patch

import odoo.tools
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestDatabaseLockdown(HttpCase):

    def test_manager_is_404_when_listing_disabled(self):
        response = self.url_open('/web/database/manager')
        self.assertEqual(response.status_code, 404)

    def test_change_password_is_404_when_listing_disabled(self):
        response = self.url_open('/web/database/change_password', data={
            'master_pwd': '',
            'master_pwd_new': '',
        })
        self.assertEqual(response.status_code, 404)

    def test_login_stays_reachable(self):
        response = self.url_open('/web/login')
        self.assertEqual(response.status_code, 200)

    def test_manager_is_not_404_when_listing_enabled(self):
        # Patch the test process only. _runtime_options is the first map in
        # the config ChainMap, so this does not rewrite odoo.conf.
        with patch.dict(odoo.tools.config._runtime_options, {'list_db': True}):
            response = self.url_open('/web/database/manager', timeout=30)
        self.assertNotEqual(response.status_code, 404)
