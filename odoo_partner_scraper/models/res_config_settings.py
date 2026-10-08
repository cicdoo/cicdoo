from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    partner_scraper_url = fields.Char(
        string='Entry URL', config_parameter='odoo_partner_scraper.entry_url',
        default='https://www.odoo.com/partners?country_all=1')
    partner_scraper_delay = fields.Float(
        string='Delay between requests (s)', config_parameter='odoo_partner_scraper.delay', default=1.0)
    partner_scraper_max_pages = fields.Integer(
        string='Max list pages per run', config_parameter='odoo_partner_scraper.max_pages', default=250)
    partner_scraper_team_id = fields.Many2one(
        'crm.team', string='Default Sales Team', config_parameter='odoo_partner_scraper.team_id')
    partner_scraper_source_id = fields.Many2one(
        'utm.source', string='Default Lead Source', config_parameter='odoo_partner_scraper.source_id')
