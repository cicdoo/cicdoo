from odoo import fields, models


class McpAccessTemplate(models.Model):
    _name = 'mcp.access.template'
    _description = 'MCP Access Template'

    name = fields.Char(required=True)
    group_ids = fields.Many2many(
        'res.groups', string="Groups",
        help="Members of any of these groups get this template's access rows.")
    active = fields.Boolean(default=True)
    model_access_ids = fields.One2many('mcp.model.access', 'template_id', string="Model Access")

    def write(self, vals):
        res = super().write(vals)
        self.env['mcp.model.access']._invalidate()
        return res

    def unlink(self):
        # template_id has ondelete='cascade': deleting a template cascades to its
        # mcp.model.access rows at the DB level, bypassing that model's own unlink()
        # (and its cache invalidation), so invalidate here too or _get_all() ormcache
        # keeps stale row ids around.
        res = super().unlink()
        self.env['mcp.model.access']._invalidate()
        return res
