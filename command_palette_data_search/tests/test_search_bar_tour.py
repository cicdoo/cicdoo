from odoo.tests import HttpCase, tagged


@tagged("post_install", "-at_install")
class TestSearchBarTour(HttpCase):
    def test_search_bar_palette_tour(self):
        self.start_tour(
            "/odoo/action-base.action_partner_form",
            "command_palette_data_search_searchbar_tour",
            login="admin",
        )
