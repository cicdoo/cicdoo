from datetime import date, datetime, timedelta

from odoo import api, models

DEPARTMENTS = [
    ('dept_management', 'Management', None),
    ('dept_sales', 'Sales', 'dept_management'),
    ('dept_procurement', 'Procurement', 'dept_management'),
    ('dept_warehouse', 'Warehouse', 'dept_management'),
    ('dept_plant', 'Production / Plant', 'dept_management'),
    ('dept_finance', 'Finance', 'dept_management'),
    ('dept_hr', 'Human Resources', 'dept_management'),
    ('dept_logistics', 'Logistics', 'dept_management'),
]

JOBS = [
    ('job_gm', 'General Manager', 'dept_management'),
    ('job_sales_mgr', 'Sales Manager', 'dept_sales'),
    ('job_sales_rep', 'Sales Representative', 'dept_sales'),
    ('job_showroom', 'Showroom Cashier', 'dept_sales'),
    ('job_purchasing', 'Purchasing Officer', 'dept_procurement'),
    ('job_wh_mgr', 'Warehouse Manager', 'dept_warehouse'),
    ('job_storekeeper', 'Storekeeper', 'dept_warehouse'),
    ('job_plant_mgr', 'Plant Manager', 'dept_plant'),
    ('job_operator', 'Production Operator', 'dept_plant'),
    ('job_qc', 'Quality Control Engineer', 'dept_plant'),
    ('job_fin_mgr', 'Finance Manager', 'dept_finance'),
    ('job_accountant', 'Accountant', 'dept_finance'),
    ('job_hr_spec', 'HR & Payroll Specialist', 'dept_hr'),
    ('job_logistics', 'Logistics Coordinator', 'dept_logistics'),
    ('job_driver', 'Truck Driver', 'dept_logistics'),
]

# (key, name, day-month of the holiday for the current year, duration in days)
# Islamic dates are astronomical estimates and move by a day or two.
HOLIDAYS_2026 = [
    ('jan7', 'Coptic Christmas', date(2026, 1, 7), 1),
    ('jan25', 'January 25 Revolution Day', date(2026, 1, 25), 1),
    ('fitr', 'Eid al-Fitr', date(2026, 3, 20), 3),
    ('apr13', 'Sham El-Nessim', date(2026, 4, 13), 1),
    ('apr25', 'Sinai Liberation Day', date(2026, 4, 25), 1),
    ('may1', 'Labour Day', date(2026, 5, 1), 1),
    ('adha', 'Arafat Day & Eid al-Adha', date(2026, 5, 26), 4),
    ('hijri', 'Islamic New Year', date(2026, 6, 16), 1),
    ('jun30', 'June 30 Revolution Day', date(2026, 6, 30), 1),
    ('jul23', 'July 23 Revolution Day', date(2026, 7, 23), 1),
    ('mawlid', "Prophet's Birthday (Mawlid)", date(2026, 8, 25), 1),
    ('oct6', 'Armed Forces Day (October 6)', date(2026, 10, 6), 1),
]


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    @api.model
    def _seed_hr(self, company):
        env = self.env
        dept = {}
        for key, name, parent in DEPARTMENTS:
            dept[key] = self._ensure('hr.department', key, {
                'name': name, 'company_id': company.id,
                'parent_id': dept[parent].id if parent else False})
        for key, name, dkey in JOBS:
            self._ensure('hr.job', key, {
                'name': name, 'department_id': dept[dkey].id, 'company_id': company.id})

        # --- work schedules: 48 h/week, Friday weekly day off ----------------
        days = [('Saturday', '5'), ('Sunday', '6'), ('Monday', '0'), ('Tuesday', '1'),
                ('Wednesday', '2'), ('Thursday', '3')]
        att = [(0, 0, {'name': f'{d} {lbl}', 'dayofweek': n, 'hour_from': a, 'hour_to': b,
                       'day_period': per, 'sequence': i * 2 + k})
               for i, (d, n) in enumerate(days)
               for k, (lbl, a, b, per) in enumerate((('Morning', 8, 12, 'morning'),
                                                     ('Afternoon', 12, 16, 'afternoon')))]
        cal48 = self._ensure('resource.calendar', 'calendar_48h', {
            'name': 'Egypt 48 hours/week (Sat-Thu, Friday off)', 'company_id': company.id,
            'tz': 'Africa/Cairo', 'attendance_ids': att})
        cal40 = env.ref('l10n_eg_hr_payroll.resource_calendar_def_40h')
        cal40.write({'tz': 'Africa/Cairo'})
        company.resource_calendar_id = cal48

        # --- public holidays ------------------------------------------------
        Leaves = env['resource.calendar.leaves']
        for key, name, start, days_n in HOLIDAYS_2026:
            if self._ref(f'holiday_{key}'):
                continue
            self._ensure('resource.calendar.leaves', f'holiday_{key}', {
                'name': name, 'company_id': company.id, 'calendar_id': False,
                'resource_id': False, 'work_entry_type_id': env.ref(
                    'hr_work_entry.work_entry_type_leave').id
                if env.ref('hr_work_entry.work_entry_type_leave', raise_if_not_found=False) else False,
                'date_from': datetime.combine(start, datetime.min.time()),
                'date_to': datetime.combine(start + timedelta(days=days_n - 1), datetime.max.time().replace(microsecond=0)),
            })

        # --- leave types ----------------------------------------------------
        unpaid_we = env.ref('hr_work_entry.work_entry_type_unpaid_leave', raise_if_not_found=False)
        sick_we = env.ref('hr_work_entry.work_entry_type_sick_leave', raise_if_not_found=False)
        annual = self._ensure('hr.leave.type', 'leave_annual', {
            'name': 'Annual Leave (21 / 30 days)', 'requires_allocation': True,
            'employee_requests': False, 'leave_validation_type': 'hr',
            'allocation_validation_type': 'hr', 'request_unit': 'day', 'company_id': company.id,
            'color': 4})
        self._ensure('hr.leave.type', 'leave_casual', {
            'name': 'Casual Leave (6 days)', 'requires_allocation': True,
            'employee_requests': False, 'leave_validation_type': 'hr',
            'allocation_validation_type': 'hr', 'request_unit': 'day', 'company_id': company.id,
            'color': 5})
        sick_vals = {
            'name': 'Sick Leave (Medical Certificate)', 'requires_allocation': False,
            'leave_validation_type': 'hr', 'request_unit': 'day', 'support_document': True,
            'company_id': company.id, 'color': 1}
        if sick_we:
            sick_vals['work_entry_type_id'] = sick_we.id
        self._ensure('hr.leave.type', 'leave_sick', sick_vals)
        self._ensure('hr.leave.type', 'leave_hajj', {
            'name': 'Hajj Leave (30 days, once per career)', 'requires_allocation': False,
            'leave_validation_type': 'hr', 'request_unit': 'day', 'company_id': company.id,
            'color': 7})
        unpaid_vals = {'name': 'Unpaid Leave', 'requires_allocation': False,
                       'leave_validation_type': 'hr', 'request_unit': 'day', 'unpaid': True,
                       'company_id': company.id, 'color': 2}
        if unpaid_we:
            unpaid_vals['work_entry_type_id'] = unpaid_we.id
        self._ensure('hr.leave.type', 'leave_unpaid', unpaid_vals)
        company.l10n_eg_annual_leave_type_id = annual

        # --- payroll: Egyptian structure linked to the salary journal ----------
        env['account.chart.template'].with_company(company)._load_payroll_accounts('eg', company)
        struct = env.ref('l10n_eg_hr_payroll.hr_payroll_structure_eg_employee_salary')
        journal = env['account.journal'].search([('company_id', '=', company.id), ('code', '=', 'SLR')], limit=1)
        struct.with_company(company).journal_id = journal
