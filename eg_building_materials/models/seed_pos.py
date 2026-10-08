from odoo import api, models


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _seed_pos(self, company):
        """Showroom point of sale of the main warehouse."""
        if self._ref('pos_showroom'):
            return
        cash = self._ensure('pos.payment.method', 'pos_pm_cash', {
            'name': 'Cash', 'journal_id': self._ref('journal_cash').id, 'company_id': company.id})
        card = self._ensure('pos.payment.method', 'pos_pm_card', {
            'name': 'Visa / Meeza (CIB terminal)', 'journal_id': self._ref('journal_cib').id,
            'company_id': company.id})
        warehouse = self._ref('wh_main')
        pos_type = self.env['stock.picking.type'].search([
            ('code', '=', 'outgoing'), ('warehouse_id', '=', warehouse.id),
            ('name', '=', 'PoS Orders')], limit=1)
        vals = {
            'name': 'Showroom - 10th of Ramadan', 'company_id': company.id,
            'payment_method_ids': [(6, 0, (cash | card).ids)],
            'receipt_header': 'Delta Building Materials S.A.E.\n10th of Ramadan City - Tax ID 100-200-300',
            'receipt_footer': 'Thank you for choosing Delta Building Materials',
        }
        if pos_type:
            vals['picking_type_id'] = pos_type.id
        self._ensure('pos.config', 'pos_showroom', vals)

