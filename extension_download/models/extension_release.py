from odoo import api, fields, models


class ExtensionRelease(models.Model):
    _name = 'extension.release'
    _description = 'Chrome Extension Release'
    _inherit = ['website.published.mixin']
    _order = 'release_date desc, id desc'
    _rec_name = 'version'

    version = fields.Char(required=True)
    release_date = fields.Date(required=True, default=fields.Date.context_today)
    changelog = fields.Html(sanitize=True)
    package = fields.Binary(attachment=True)
    package_filename = fields.Char()
    is_latest = fields.Boolean(compute='_compute_is_latest')

    @api.depends('is_published', 'release_date', 'version')
    def _compute_is_latest(self):
        latest = self.search([('is_published', '=', True)], limit=1)
        for rec in self:
            rec.is_latest = bool(latest) and rec.id == latest.id

    def _compute_website_url(self):
        super()._compute_website_url()
        for rec in self:
            rec.website_url = '/odoo-extension'
