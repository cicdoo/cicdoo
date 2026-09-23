from odoo import api, fields, models
from odoo.exceptions import ValidationError

# Kept in sync with mcp.tools._DENYLIST_METHODS: rejected at data-entry time too,
# so an admin gets immediate feedback instead of a silent runtime AccessError.
_DENYLIST_METHODS = {
    'create', 'write', 'unlink', 'read', 'search', 'search_read', 'search_count',
    'fields_get', 'sudo', 'with_user', 'with_company', 'with_context',
    'check_access_rights', 'check_access_rule', 'check_field_access_rights',
    'export_data', 'load',
}


class McpAccessMethod(models.Model):
    _name = 'mcp.access.method'
    _description = 'MCP Allow-Listed Model Method'
    _rec_name = 'method_name'

    access_id = fields.Many2one('mcp.model.access', required=True, ondelete='cascade', index=True)
    method_name = fields.Char(required=True)
    description = fields.Text(help="Shown to the LLM to explain what this method does.")

    _sql_constraints = [
        ('access_method_uniq', 'unique(access_id, method_name)',
         "This method is already allow-listed for this model access entry."),
    ]

    @api.constrains('method_name')
    def _check_method_name(self):
        for record in self:
            name = record.method_name or ''
            if name.startswith('_') or name in _DENYLIST_METHODS:
                raise ValidationError(
                    "Method '%s' cannot be allow-listed: private methods and core ORM "
                    "primitives must go through the dedicated MCP tools instead." % name)
