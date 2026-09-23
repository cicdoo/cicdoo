import json

from odoo import api, fields, models, tools
from odoo.exceptions import ValidationError

_LOGICAL_OPS = {'&', '|', '!'}


class McpModelAccess(models.Model):
    _name = 'mcp.model.access'
    _description = 'MCP Model Access'
    _rec_name = 'model_name'

    model_id = fields.Many2one(
        'ir.model', string="Model", required=True, ondelete='cascade',
        domain="[('transient', '=', False)]",
    )
    model_name = fields.Char(
        string="Technical Name", related='model_id.model', store=True, index=True, readonly=True)
    active = fields.Boolean(default=True)

    allow_search = fields.Boolean(string="Search", default=False)
    allow_read = fields.Boolean(string="Read", default=False)
    allow_create = fields.Boolean(string="Create", default=False)
    allow_write = fields.Boolean(string="Write", default=False)
    allow_unlink = fields.Boolean(string="Unlink", default=False)
    allow_as_resource = fields.Boolean(
        string="Expose as resource", default=False,
        help="Enables the odoo://{model}/{id} resource template for this model.",
    )
    allow_binary_fields = fields.Boolean(
        string="Allow binary fields", default=False,
        help="Binary-typed fields (images, attachments, ...) are stripped from tool "
             "results unless this is enabled, to keep payloads small and out of LLM context.",
    )

    max_records = fields.Integer(string="Max records per search", default=80, required=True)
    extra_domain = fields.Char(
        string="Extra domain (JSON)",
        help="A JSON-encoded Odoo domain, always ANDed onto every search this model allows, "
             "regardless of what the caller asks for. Never evaluated as code.",
    )
    description = fields.Text(help="Shown to the LLM to explain what this model is for.")

    _sql_constraints = [
        ('model_uniq', 'unique(model_id)', "A model can only have one MCP access entry."),
    ]

    @api.constrains('extra_domain')
    def _check_extra_domain(self):
        for record in self:
            if not record.extra_domain:
                continue
            try:
                domain = json.loads(record.extra_domain)
            except ValueError as exc:
                raise ValidationError("Extra domain must be valid JSON.") from exc
            if not isinstance(domain, list):
                raise ValidationError("Extra domain must be a JSON list (an Odoo domain).")
            for item in domain:
                if item in _LOGICAL_OPS:
                    continue
                if isinstance(item, (list, tuple)) and len(item) == 3:
                    continue
                raise ValidationError(
                    "Extra domain entries must be 3-element [field, operator, value] "
                    "leaves or one of '&', '|', '!'."
                )

    @api.constrains('max_records')
    def _check_max_records(self):
        for record in self:
            if record.max_records <= 0:
                raise ValidationError("Max records per search must be strictly positive.")

    def _invalidate(self):
        self.env.registry.clear_cache()

    def write(self, vals):
        res = super().write(vals)
        self._invalidate()
        return res

    def unlink(self):
        res = super().unlink()
        self._invalidate()
        return res

    @api.model
    @tools.ormcache('model_name')
    def _get(self, model_name):
        """Cached lookup of the access row for a model, keyed by model name.
        Returns None when the model isn't allow-listed (default-deny)."""
        record = self.sudo().search([('model_name', '=', model_name)], limit=1)
        return record.id or None

    def _get_extra_domain(self):
        self.ensure_one()
        if not self.extra_domain:
            return []
        return json.loads(self.extra_domain)
