from odoo import fields, models


class WebScraperPage(models.Model):
    _name = 'web.scraper.page'
    _description = 'Web Scraper Page'
    _order = 'id asc'

    run_id = fields.Many2one(
        'web.scraper.run', string='Run', required=True,
        ondelete='cascade', index=True,
    )
    url = fields.Char(required=True, index=True)
    depth = fields.Integer(default=0)
    parent_url = fields.Char(help='URL of the page that linked to this one.')
    state = fields.Selection(
        [
            ('pending', 'Pending'),
            ('fetched', 'Fetched'),
            ('failed', 'Failed'),
            ('skipped', 'Skipped'),
        ],
        default='pending', required=True, index=True,
    )
    http_status = fields.Integer(string='HTTP Status')
    content_type = fields.Char()
    extraction_method = fields.Selection(
        [('dom', 'DOM Text'), ('json_island', 'DOM + JSON Data Island')],
        default='dom',
        help="How text_content was derived. 'JSON Data Island' means the visible "
             "HTML was near-empty (a JS-rendered shell) and content/links were "
             "recovered from an embedded <script type=\"application/json\"> blob.",
    )
    title = fields.Char()
    text_content = fields.Text(string='Extracted Text')
    attachment_id = fields.Many2one('ir.attachment', string='Raw Body', ondelete='set null')
    skip_reason = fields.Char()
    error_message = fields.Char()
    fetched_at = fields.Datetime()

    _sql_constraints = [
        ('run_url_uniq', 'UNIQUE(run_id, url)', 'This URL is already queued/fetched for this run.'),
    ]
