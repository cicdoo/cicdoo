from odoo import fields, models


class AutomechanikaExhibitor(models.Model):
    _name = 'automechanika.exhibitor'
    _description = "Automechanika Exhibitor"
    _order = 'name, id'

    run_id = fields.Many2one(
        'automechanika.scraper.run', string="Run", required=True, ondelete='cascade', index=True)
    rewrite_id = fields.Char(required=True, index=True)
    name = fields.Char(required=True)
    detail_url = fields.Char()
    website = fields.Char()
    email = fields.Char()
    phone = fields.Char()
    street = fields.Char()
    city = fields.Char()
    country_code = fields.Char()
    hall = fields.Char()
    stand = fields.Char()
    description = fields.Text()
    categories = fields.Text()
    source_modified = fields.Char()
    scrape_state = fields.Selection(
        [('pending', "Pending"), ('done', "Done"), ('failed', "Failed")],
        default='pending', required=True)
    error = fields.Text()

    _sql_constraints = [
        ('rewrite_id_run_uniq', 'unique(run_id, rewrite_id)',
         "An exhibitor can only appear once per run."),
    ]
