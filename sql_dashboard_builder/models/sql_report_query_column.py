from odoo import fields, models


class SqlReportQueryColumn(models.Model):
    _name = 'sql.report.query.column'
    _description = 'SQL Report Query Output Column'
    _order = 'sequence, id'

    query_id = fields.Many2one('sql.report.query', required=True, ondelete='cascade')
    name = fields.Char(required=True)
    label = fields.Char(required=True)
    field_type = fields.Char(string="Type")
    sequence = fields.Integer(default=10)
