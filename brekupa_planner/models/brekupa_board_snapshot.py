import uuid

from odoo import api, fields, models
from odoo.tools import consteq


class BrekupaBoardSnapshot(models.Model):
    _name = 'brekupa.board.snapshot'
    _description = 'Brekupa Warehouse/TV Board Snapshot'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    access_token = fields.Char(required=True, copy=False, default=lambda self: str(uuid.uuid4()))
    data = fields.Json(string="Published Data")
    published_at = fields.Datetime()
    full_url = fields.Char(compute='_compute_full_url')

    _sql_constraints = [
        ('company_uniq', 'unique(company_id)', "Each company can only have one board snapshot."),
    ]

    @api.depends('access_token')
    def _compute_full_url(self):
        for rec in self:
            rec.full_url = "%s/brekupa/board/%s" % (rec.get_base_url(), rec.access_token)

    @api.model
    def _get_or_create_for_company(self, company):
        snapshot = self.search([('company_id', '=', company.id)], limit=1)
        if not snapshot:
            snapshot = self.create({'company_id': company.id})
        return snapshot

    def action_regenerate_token(self):
        for rec in self:
            rec.access_token = str(uuid.uuid4())

    def _check_share_access(self, token):
        self.ensure_one()
        return bool(token) and consteq(token, self.access_token)

    def action_publish(self, date_from, date_to):
        """Freeze the jobs planned in [date_from, date_to] into this snapshot.

        Warehouse/TV never query brekupa.job live: they only ever see this
        frozen payload, so stock is never pulled against a schedule that's
        still being reshuffled by the planner.
        """
        self.ensure_one()
        jobs = self.env['brekupa.job'].search([
            ('company_id', '=', self.company_id.id),
            ('planned_date', '>=', date_from),
            ('planned_date', '<=', date_to),
        ])
        jobs.write({'is_published': True})

        tv_rows = []
        warehouse_rows = []
        for job in jobs:
            tv_rows.append({
                'id': job.id,
                'engineer': ', '.join(job.engineer_ids.mapped('name')),
                'city': job.city or '',
                'date': job.planned_date.isoformat() if job.planned_date else '',
                'start': job.planned_start,
                'duration': job.planned_duration,
                'state': job.state,
                'state_color': job.state_color,
                'state_icon': job.state_icon,
            })
            if job.equipment_line_ids:
                warehouse_rows.append({
                    'job_id': job.id,
                    'job_name': job.name,
                    'engineer': ', '.join(job.engineer_ids.mapped('name')),
                    'date': job.planned_date.isoformat() if job.planned_date else '',
                    'lines': [{
                        'id': line.id,
                        'label': line.equipment_id.name,
                        'article_number': line.article_number or '',
                        'qty': line.qty,
                    } for line in job.equipment_line_ids],
                })

        self.data = {'tv': tv_rows, 'warehouse': warehouse_rows}
        self.published_at = fields.Datetime.now()
        return True
