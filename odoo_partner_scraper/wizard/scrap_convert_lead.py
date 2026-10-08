from odoo import api, fields, models


class ScrapConvertLead(models.TransientModel):
    _name = 'odoo.partner.scrap.convert.lead'
    _description = 'Convert scraped partners to leads'

    scrap_ids = fields.Many2many('odoo.partner.scrap', string='Partners')
    team_id = fields.Many2one('crm.team', string='Sales Team')
    user_id = fields.Many2one('res.users', string='Salesperson')
    source_id = fields.Many2one('utm.source', string='Source')

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        ids = self.env.context.get('active_ids') or []
        if self.env.context.get('active_model') == 'odoo.partner.scrap' and ids:
            res['scrap_ids'] = [(6, 0, ids)]
        Param = self.env['ir.config_parameter'].sudo()
        team = int(Param.get_param('odoo_partner_scraper.team_id') or 0)
        res.setdefault('team_id', team or False)
        res['source_id'] = self.env['odoo.partner.scrap']._default_source_id()
        return res

    def action_convert(self):
        self.ensure_one()
        leads = self.scrap_ids.with_context(
            convert_team_id=self.team_id.id, convert_user_id=self.user_id.id,
            convert_source_id=self.source_id.id).action_convert_to_lead()
        return {
            'type': 'ir.actions.act_window', 'name': 'Leads', 'res_model': 'crm.lead',
            'view_mode': 'list,form', 'domain': [('id', 'in', leads.ids)],
        }
