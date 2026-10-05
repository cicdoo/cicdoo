from odoo import api, fields, models, tools
from odoo.exceptions import ValidationError

MIN_TERM_LENGTH = 2


class CommandPaletteSearchModel(models.Model):
    _name = "command.palette.search.model"
    _description = "Command Palette Searchable Model"
    _order = "sequence, id"

    model_id = fields.Many2one(
        "ir.model", string="Model", required=True, ondelete="cascade", index=True
    )
    model_name = fields.Char(string="Technical Name", related="model_id.model", store=True)
    sequence = fields.Integer(default=10)
    limit = fields.Integer(default=5, help="Maximum number of results for this model.")
    icon = fields.Char(help="Optional FontAwesome class, e.g. fa-user")
    active = fields.Boolean(default=True)

    _sql_constraints = [
        ("model_uniq", "unique(model_id)", "This model is already configured."),
    ]

    @api.constrains("limit")
    def _check_limit(self):
        for rec in self:
            if not 1 <= rec.limit <= 20:
                raise ValidationError(self.env._("Limit must be between 1 and 20."))

    @api.model_create_multi
    def create(self, vals_list):
        self.env.registry.clear_cache()
        return super().create(vals_list)

    def write(self, vals):
        self.env.registry.clear_cache()
        return super().write(vals)

    def unlink(self):
        self.env.registry.clear_cache()
        return super().unlink()

    @api.model
    @tools.ormcache()
    def _get_search_config(self):
        rows = self.sudo().search([("model_id.model", "!=", False)])
        return [(r.model_name, r.limit, r.icon or "") for r in rows]

    @api.model
    def search_data(self, term, limit_total=40):
        """Search records of the configured models, as the current user."""
        term = (term or "").strip()
        if len(term) < MIN_TERM_LENGTH:
            return []
        limit_total = min(int(limit_total), 40)
        results = []
        for model, limit, icon in self._get_search_config():
            if len(results) >= limit_total:
                break
            if model not in self.env:
                continue
            Model = self.env[model]
            if not Model.has_access("read"):
                continue
            label = self.env["ir.model"]._get(model).name
            limit = min(limit, limit_total - len(results))
            for rec_id, display_name in Model.name_search(term, limit=limit):
                results.append({
                    "model": model,
                    "id": rec_id,
                    "display_name": display_name,
                    "model_label": label,
                    "icon": icon,
                })
        return results
