import random
from datetime import date, timedelta

from odoo import api, fields, models

# key, name, sex, birth date, governorate code, department, job, wage, housing, transport, other,
# hired years ago, calendar (48 = plant schedule), marital, bank
EMPLOYEES = [
    ('ahmed_fathy', 'Ahmed Fathy El-Sayed', 'male', date(1972, 3, 14), '01', 'dept_management', 'job_gm', 48000, 3000, 2000, 2500, 14, 40, 'married', 'cib'),
    ('mona_hassan', 'Mona Hassan Abdel-Aziz', 'female', date(1980, 7, 2), '01', 'dept_finance', 'job_fin_mgr', 30000, 1500, 1500, 1500, 11, 40, 'married', 'cib'),
    ('khaled_ibrahim', 'Khaled Ibrahim Mansour', 'male', date(1985, 11, 23), '02', 'dept_sales', 'job_sales_mgr', 26000, 1500, 1500, 1500, 9, 40, 'married', 'nbe'),
    ('sara_mostafa', 'Sara Mostafa Kamel', 'female', date(1992, 1, 19), '01', 'dept_sales', 'job_sales_rep', 12000, 500, 800, 700, 4, 40, 'single', 'cib'),
    ('omar_adel', 'Omar Adel Zaki', 'male', date(1994, 5, 30), '12', 'dept_sales', 'job_sales_rep', 11000, 500, 800, 700, 3, 40, 'single', 'nbe'),
    ('nour_samir', 'Nour Samir Fouad', 'female', date(1998, 9, 8), '01', 'dept_sales', 'job_showroom', 7500, 300, 500, 400, 2, 40, 'single', 'nbe'),
    ('hossam_mahmoud', 'Hossam Mahmoud Tawfik', 'male', date(1983, 2, 11), '12', 'dept_procurement', 'job_purchasing', 15000, 800, 1000, 800, 8, 40, 'married', 'cib'),
    ('tarek_salah', 'Tarek Salah El-Din', 'male', date(1976, 12, 5), '12', 'dept_warehouse', 'job_wh_mgr', 20000, 1000, 1200, 1000, 12, 48, 'married', 'nbe'),
    ('mahmoud_anwar', 'Mahmoud Anwar Hegazy', 'male', date(1988, 4, 17), '12', 'dept_warehouse', 'job_storekeeper', 8500, 400, 600, 500, 5, 48, 'married', 'nbe'),
    ('yasser_nabil', 'Yasser Nabil Shawky', 'male', date(1991, 8, 25), '12', 'dept_warehouse', 'job_storekeeper', 8000, 400, 600, 500, 3, 48, 'single', 'nbe'),
    ('mohamed_radwan', 'Mohamed Radwan Soliman', 'male', date(1974, 6, 9), '12', 'dept_plant', 'job_plant_mgr', 28000, 1500, 1500, 1500, 13, 48, 'married', 'cib'),
    ('eman_gamal', 'Eman Gamal El-Deeb', 'female', date(1989, 10, 21), '01', 'dept_plant', 'job_qc', 16000, 800, 1000, 800, 6, 48, 'married', 'cib'),
    ('islam_hamdy', 'Islam Hamdy Rizk', 'male', date(1995, 3, 3), '12', 'dept_plant', 'job_operator', 7000, 300, 500, 400, 2, 48, 'single', 'nbe'),
    ('ashraf_ali', 'Ashraf Ali Ghoneim', 'male', date(1990, 1, 27), '12', 'dept_plant', 'job_operator', 7200, 300, 500, 400, 4, 48, 'married', 'nbe'),
    ('hany_mamdouh', 'Hany Mamdouh Said', 'male', date(1986, 9, 15), '12', 'dept_plant', 'job_operator', 7800, 300, 500, 400, 7, 48, 'married', 'nbe'),
    ('rania_wagdy', 'Rania Wagdy Shaker', 'female', date(1993, 12, 12), '01', 'dept_finance', 'job_accountant', 13000, 600, 900, 700, 5, 40, 'single', 'cib'),
    ('heba_youssef', 'Heba Youssef Nasr', 'female', date(1990, 5, 6), '01', 'dept_hr', 'job_hr_spec', 14000, 700, 900, 700, 6, 40, 'married', 'cib'),
    ('walid_farag', 'Walid Farag Metwally', 'male', date(1984, 11, 1), '12', 'dept_logistics', 'job_logistics', 12500, 600, 900, 700, 7, 48, 'married', 'nbe'),
    ('sayed_hosny', 'El-Sayed Hosny Badawi', 'male', date(1979, 8, 18), '12', 'dept_logistics', 'job_driver', 7600, 300, 500, 600, 10, 48, 'married', 'nbe'),
    ('adel_gaber', 'Adel Gaber Mekawy', 'male', date(1987, 2, 28), '12', 'dept_logistics', 'job_driver', 7400, 300, 500, 600, 5, 48, 'married', 'nbe'),
]

# Social-insurance subscription wage ceiling used for the demo (EGP / month).
# Review against the current Social Insurance Authority schedule before real use.
SI_CEILING = 16700


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _seed_employees(self, company):
        env = self.env
        rnd = random.Random(2026)
        today = fields.Date.context_today(self)
        egypt = env.ref('base.eg')
        eg_struct_type = env.ref('l10n_eg_hr_payroll.structure_type_employee_eg')
        cal = {40: env.ref('l10n_eg_hr_payroll.resource_calendar_def_40h'),
               48: self._ref('calendar_48h', 'resource.calendar')}
        banks = {'cib': self._ref('bank_cib', 'res.bank'), 'nbe': self._ref('bank_nbe', 'res.bank')}
        contract_type = env.ref('hr.contract_type_permanent', raise_if_not_found=False)
        mgr = {}
        for (key, name, sex, bday, gov, dkey, jkey, wage, hous, trans, other, years,
             cal_h, marital, bank) in EMPLOYEES:
            if self._ref(f'emp_{key}'):
                continue
            start = (today - timedelta(days=int(years * 365.25))).replace(day=1)
            nid = '%s%s%s%03d%d%d' % ('3' if bday.year >= 2000 else '2', bday.strftime('%y%m%d'), gov,
                                      rnd.randint(1, 999), 1 if sex == 'male' else 2, rnd.randint(0, 9))
            ref_wage = min(wage, SI_CEILING)
            vals = {
                'name': name, 'company_id': company.id, 'sex': sex, 'birthday': bday,
                'identification_id': nid, 'ssnid': '%09d' % rnd.randint(10 ** 8, 10 ** 9 - 1),
                'country_id': egypt.id, 'private_country_id': egypt.id, 'place_of_birth': 'Cairo' if gov == '01' else 'Sharqia',
                'country_of_birth': egypt.id, 'marital': marital, 'tz': 'Africa/Cairo',
                'work_email': name.split()[0].lower() + '.' + name.split()[-1].lower().replace('-', '') + '@delta-bm.example.com',
                'work_phone': '+20 15 4412 30%02d' % rnd.randint(10, 99),
                'private_phone': '+20 10%d %03d %04d' % (rnd.randint(0, 2), rnd.randint(100, 999), rnd.randint(1000, 9999)),
                'private_city': 'Cairo' if gov == '01' else '10th of Ramadan City',
                'private_street': '%d Street %d' % (rnd.randint(1, 80), rnd.randint(1, 30)),
                'department_id': self._ref(dkey, 'hr.department').id,
                'job_id': self._ref(jkey, 'hr.job').id,
                'job_title': self._ref(jkey, 'hr.job').name,
                'resource_calendar_id': cal[cal_h].id,
                'structure_type_id': eg_struct_type.id,
                'wage': wage, 'contract_date_start': start, 'date_version': start,
                'l10n_eg_housing_allowance': hous, 'l10n_eg_transportation_allowance': trans,
                'l10n_eg_other_allowances': other, 'l10n_eg_social_insurance_reference': ref_wage,
                'l10n_eg_total_leave_days': 30 if years >= 10 else 21,
            }
            if contract_type:
                vals['contract_type_id'] = contract_type.id
            emp = self._ensure('hr.employee', f'emp_{key}', vals)
            if dkey == 'dept_management' and jkey == 'job_gm':
                mgr['gm'] = emp
            acc_no = 'EG%02d%s%s' % (rnd.randint(10, 99), '0010' if bank == 'cib' else '0003', ''.join(
                str(rnd.randint(0, 9)) for _ in range(21)))
            env["res.partner.bank"].create({
                'acc_number': acc_no, 'bank_id': banks[bank].id, 'partner_id': emp.work_contact_id.id,
                'allow_out_payment': True, 'currency_id': company.currency_id.id})
        for key, *_ in EMPLOYEES:
            emp = self._ref(f'emp_{key}', 'hr.employee')
            if emp and not emp.bank_account_ids and emp.work_contact_id.bank_ids:
                emp.bank_account_ids = [(6, 0, emp.work_contact_id.bank_ids.ids)]
        # reporting line
        gm = self._ref('emp_ahmed_fathy', 'hr.employee')
        for key, dept_key in (('mona_hassan', 'dept_finance'), ('khaled_ibrahim', 'dept_sales'),
                              ('hossam_mahmoud', 'dept_procurement'), ('tarek_salah', 'dept_warehouse'),
                              ('mohamed_radwan', 'dept_plant'), ('heba_youssef', 'dept_hr'),
                              ('walid_farag', 'dept_logistics')):
            emp = self._ref(f'emp_{key}', 'hr.employee')
            if emp and not emp.parent_id:
                emp.parent_id = gm
                emp.department_id.manager_id = emp
        for emp in self.env['hr.employee'].search([('company_id', '=', company.id), ('parent_id', '=', False),
                                                   ('id', '!=', gm.id)]):
            mgr_emp = emp.department_id.manager_id
            if mgr_emp and mgr_emp != emp:
                emp.parent_id = mgr_emp
