from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    chrome_web_store_url = fields.Char(
        string='Chrome Web Store URL',
        config_parameter='extension_download.chrome_web_store_url')
