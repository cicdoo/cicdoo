from calendar import monthrange
from datetime import date, datetime, timedelta

from odoo import api, fields, models

# employee, leave type, from, to (month-day of the current year), label
LEAVES = [
    ('sara_mostafa', 'leave_annual', (8, 9), (8, 13), 'Summer annual leave'),
    ('mahmoud_anwar', 'leave_annual', (8, 16), (8, 20), 'Family trip'),
    ('hany_mamdouh', 'leave_sick', (7, 12), (7, 13), 'Flu - medical certificate'),
    ('ashraf_ali', 'leave_sick', (9, 14), (9, 15), 'Back pain - medical certificate'),
    ('yasser_nabil', 'leave_unpaid', (8, 23), (8, 24), 'Personal matters (unpaid)'),
    ('eman_gamal', 'leave_casual', (9, 6), (9, 6), 'Casual leave'),
    ('khaled_ibrahim', 'leave_annual', (10, 25), (10, 29), 'Planned annual leave'),
]

ATTENDANCE_EMPLOYEES = ['sara_mostafa', 'omar_adel', 'nour_samir', 'mahmoud_anwar', 'yasser_nabil',
                        'islam_hamdy', 'hany_mamdouh', 'rania_wagdy', 'heba_youssef']


class EgBmSeed(models.AbstractModel):
    _inherit = 'eg.bm.seed'

    # ------------------------------------------------------------------
    @api.model
    def _seed_leaves(self, company, today):
        Alloc = self.env['hr.leave.allocation']
        annual = self._ref('leave_annual')
        casual = self._ref('leave_casual')
        jan1 = date(today.year, 1, 1)
        for emp in self.env['hr.employee'].search([('company_id', '=', company.id)]):
            if not self.env['ir.model.data'].search_count([
                    ('module', '=', 'eg_building_materials'), ('model', '=', 'hr.employee'),
                    ('res_id', '=', emp.id)]):
                continue
            for ltype, days in ((annual, emp.l10n_eg_total_leave_days), (casual, 6)):
                key = f'alloc_{ltype.id}_{emp.id}'
                if self._ref(key):
                    continue
                alloc = Alloc.create({
                    'name': f'{ltype.name} {today.year}', 'employee_id': emp.id,
                    'holiday_status_id': ltype.id, 'number_of_days': days,
                    'allocation_type': 'regular', 'date_from': jan1})
                alloc.action_approve()
                self._ensure_xmlid('hr.leave.allocation', key, alloc)
        Leave = self.env['hr.leave'].with_context(leave_fast_create=True, mail_activity_quick_update=True)
        for i, (ekey, lkey, start, end, label) in enumerate(LEAVES):
            xid = f'leave_{i:02d}'
            if self._ref(xid):
                continue
            leave = Leave.create({
                'name': label, 'employee_id': self._ref(f'emp_{ekey}').id,
                'holiday_status_id': self._ref(lkey).id,
                'request_date_from': date(today.year, *start), 'request_date_to': date(today.year, *end)})
            if leave.state == 'confirm':
                leave.action_approve()
            if leave.state == 'validate1':
                leave.action_validate()
            self._ensure_xmlid('hr.leave', xid, leave)

    @api.model
    def _seed_attendance(self, company, today):
        Att = self.env['hr.attendance']
        for ekey in ATTENDANCE_EMPLOYEES:
            emp = self._ref(f'emp_{ekey}', 'hr.employee')
            for back in range(1, 15):
                day = today - timedelta(days=back)
                if day.weekday() == 4:  # Friday: weekly day off
                    continue
                if emp.resource_calendar_id.hours_per_week < 45 and day.weekday() == 5:
                    continue  # office staff do not work on Saturday
                key = f'att_{ekey}_{day:%Y%m%d}'
                if self._ref(key):
                    continue
                start = datetime(day.year, day.month, day.day, 6, 40 + (back * 7 + len(ekey)) % 20)
                att = Att.create({'employee_id': emp.id, 'check_in': start,
                                  'check_out': start + timedelta(hours=8, minutes=(back * 11) % 40)})
                self._ensure_xmlid('hr.attendance', key, att)

    @api.model
    def _seed_payroll(self, company):
        today = fields.Date.context_today(self)
        self._seed_leaves(company, today)
        self._seed_attendance(company, today)
        struct = self.env.ref('l10n_eg_hr_payroll.hr_payroll_structure_eg_employee_salary')
        employees = self.env['hr.employee'].search([
            ('company_id', '=', company.id),
            ('id', 'in', [self._ref(f'emp_{e[0]}', 'hr.employee').id for e in self._employees()])])
        for back in (3, 2, 1):
            month = today.month - back
            year = today.year
            if month < 1:
                month += 12
                year -= 1
            start = date(year, month, 1)
            end = date(year, month, monthrange(year, month)[1])
            key = f'payrun_{year}{month:02d}'
            run = self._ref(key)
            if not run:
                run = self._ensure('hr.payslip.run', key, {
                    'name': f'Salaries {start:%B %Y}', 'date_start': start, 'date_end': end,
                    'company_id': company.id})
            if run.state in ('01_ready',):
                for emp in employees - run.slip_ids.employee_id:
                    self.env['hr.payslip'].create({
                        'employee_id': emp.id, 'version_id': emp.version_id.id, 'struct_id': struct.id,
                        'date_from': start, 'date_to': end, 'payslip_run_id': run.id,
                        'name': f'Salary slip - {emp.name} - {start:%B %Y}', 'company_id': company.id})
                run.slip_ids.filtered(lambda s: s.state == 'draft').compute_sheet()
                run.action_validate()
            run.slip_ids.move_id.filtered(lambda m: m.state == 'draft').action_post()

    @api.model
    def _employees(self):
        from .seed_employees import EMPLOYEES
        return EMPLOYEES
