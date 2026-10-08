import logging
from datetime import date, timedelta

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

MODULE = 'eg_building_materials'


class EgBmSeed(models.AbstractModel):
    """Idempotent seeding of the Egyptian building-materials company.

    Every record is registered under an xml id of this module, so running
    the seed again (module upgrade) never duplicates anything.
    """
    _name = 'eg.bm.seed'
    _description = 'Egyptian building materials seeding'

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @api.model
    def _ref(self, name, model=None):
        rec = self.env.ref(f'{MODULE}.{name}', raise_if_not_found=False)
        return rec if rec and rec.exists() else (self.env[model] if model else None)

    @api.model
    def _ensure(self, model, name, vals, update=False):
        """Return the record registered as ``MODULE.name`` creating it if needed."""
        rec = self._ref(name, model)
        if rec:
            if update:
                rec.write(vals)
            return rec
        rec = self.env[model].create(vals)
        self.env['ir.model.data'].create({
            'module': MODULE, 'name': name, 'model': model,
            'res_id': rec.id, 'noupdate': True,
        })
        return rec

    @api.model
    def _sref(self, xmlid):
        return self.env.ref(xmlid)

    # ------------------------------------------------------------------
    @api.model
    def run(self):
        _logger.info('eg_building_materials: seeding')
        self = self.with_context(tracking_disable=True, mail_notrack=True, mail_create_nolog=True)
        company = self._seed_company()
        self = self.with_company(company)
        self._seed_accounting(company)
        self._seed_hr(company)
        self._seed_catalog(company)
        self._seed_stock(company)
        self._seed_employees(company)
        self._seed_trade(company)
        self._seed_accounting_entries(company)
        self._seed_mrp(company)
        self._seed_pos(company)
        self._seed_payroll(company)
        self._seed_translations(company)
        _logger.info('eg_building_materials: seeding done')

    # ------------------------------------------------------------------
    # company, currencies, chart of accounts
    # ------------------------------------------------------------------
    @api.model
    def _seed_company(self):
        env = self.env
        company = env.ref('base.main_company')
        egp = env.ref('base.EGP')
        currencies = egp | env.ref('base.USD') | env.ref('base.EUR')
        currencies.write({'active': True})
        egypt = env.ref('base.eg')
        company.write({
            'name': 'Delta Building Materials S.A.E.',
            'street': 'Plot 12, Industrial Zone B1',
            'street2': '10th of Ramadan City',
            'city': '10th of Ramadan City',
            'state_id': env.ref('base.state_eg_shr').id,
            'zip': '44629',
            'country_id': egypt.id,
            'phone': '+20 15 4412 3000',
            'email': 'info@delta-bm.example.com',
            'website': 'https://www.delta-bm.example.com',
            'vat': '100-200-300',
            'company_registry': 'CR 245871 - Cairo',
        })
        if company.currency_id != egp:
            company.currency_id = egp
        # the default pricelist was created in the original (USD) company currency
        self.env['product.pricelist'].search([('currency_id', '!=', egp.id)]).write({'currency_id': egp.id})
        # a few demo rates
        today = fields.Date.context_today(self)
        rate_model = env['res.currency.rate']
        for cur, rate in (('USD', 0.0205), ('EUR', 0.0178)):
            for months, factor in ((12, 1.45), (6, 1.2), (3, 1.08), (0, 1.0)):
                d = (today.replace(day=1) - timedelta(days=30 * months))
                cur_rec = env.ref(f'base.{cur}')
                if not rate_model.search([('currency_id', '=', cur_rec.id), ('name', '=', d),
                                          ('company_id', '=', company.id)]):
                    rate_model.create({'currency_id': cur_rec.id, 'name': d,
                                       'company_id': company.id, 'rate': round(rate * factor, 6)})
        if hasattr(env.registry, '_auto_install_template'):
            # on a fresh database `account` queues the generic chart for the main company;
            # the Egyptian chart is loaded explicitly below instead
            del env.registry._auto_install_template
        if company.chart_template != 'eg':
            env['account.chart.template']._load('eg', company, install_demo=False)
        company.write({'fiscalyear_last_day': 31, 'fiscalyear_last_month': '12'})
        return company
