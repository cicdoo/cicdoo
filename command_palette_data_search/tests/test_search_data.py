from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestSearchData(TransactionCase):
    def test_short_term(self):
        self.assertEqual(self.env["command.palette.search.model"].search_data("a"), [])

    def test_partner_found_and_limit(self):
        self.env["res.partner"].create([{"name": f"Zqxv Test {i}"} for i in range(10)])
        cfg = self.env["command.palette.search.model"].search(
            [("model_name", "=", "res.partner")]
        )
        cfg.limit = 3
        res = self.env["command.palette.search.model"].search_data("Zqxv")
        self.assertEqual(len([r for r in res if r["model"] == "res.partner"]), 3)

    def test_no_access_skipped(self):
        user = self.env["res.users"].create({
            "name": "Portal U", "login": "portal_u_cp",
            "group_ids": [Command.set([self.env.ref("base.group_portal").id])],
        })
        res = self.env["command.palette.search.model"].with_user(user).search_data("Zqxv")
        self.assertFalse([r for r in res if r["model"] == "account.move"])
