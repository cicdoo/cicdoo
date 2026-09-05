import datetime

from odoo import _, fields, http
from odoo.exceptions import AccessError
from odoo.http import request

ADMIN = 'brekupa_planner.group_brekupa_admin'
PLANNER = 'brekupa_planner.group_brekupa_planner'
DISPATCHER = 'brekupa_planner.group_brekupa_dispatcher_viewer'
ENGINEER = 'brekupa_planner.group_brekupa_engineer'
WAREHOUSE = 'brekupa_planner.group_brekupa_warehouse'

WEEKDAY_LABELS = ["Ma", "Di", "Wo", "Do", "Vr", "Za", "Zo"]
UNASSIGNED = 0


def _has_group(*group_xmlids):
    user = request.env.user
    return any(user.has_group(g) for g in group_xmlids)


def _require_group(*group_xmlids):
    if not _has_group(*group_xmlids):
        raise AccessError(_("You don't have access to this screen."))


def _parse_monday(week):
    """Return the Monday (date) for the ISO week that `week` (any date in
    it, or falsy for the current week) falls in."""
    if week:
        try:
            day = fields.Date.from_string(week)
        except ValueError:
            day = fields.Date.context_today(request.env.user)
    else:
        day = fields.Date.context_today(request.env.user)
    return day - datetime.timedelta(days=day.weekday())


def _week_days(monday):
    """Monday..Friday date objects for the week starting on `monday`."""
    return [monday + datetime.timedelta(days=i) for i in range(5)]


def _format_float_time(value):
    hours = int(value or 0)
    minutes = round(((value or 0) - hours) * 60)
    return "%02d:%02d" % (hours, minutes)


def _group_planner_rows(jobs, engineers, days):
    """Server-side equivalent of the deleted OWL PlannerBoard's jobsFor()
    grouping: one row per engineer (+ Unassigned), one cell per day, each
    cell holding the jobs for that engineer/day."""
    day_isos = [d.isoformat() for d in days]
    rows = []
    for engineer in engineers:
        rows.append({'id': engineer['id'], 'name': engineer['name'], 'color': engineer['color']})
    rows.append({'id': UNASSIGNED, 'name': _("Unassigned"), 'color': '#9CA3AF'})

    for job in jobs:
        job['block_height_px'] = max(job['duration'] or 0, 0.5) * 44

    for row in rows:
        row['cells'] = []
        for iso in day_isos:
            if row['id'] == UNASSIGNED:
                cell_jobs = [j for j in jobs if j['date'] == iso and not j['engineer_ids']]
            else:
                cell_jobs = [j for j in jobs if j['date'] == iso and row['id'] in j['engineer_ids']]
            row['cells'].append(cell_jobs)
    return rows


class BrekupaPlannerController(http.Controller):

    # ---------------------------------------------------------------
    # pages
    # ---------------------------------------------------------------

    @http.route('/brekupa/planner', type='http', auth='user', website=False)
    def planner_page(self, week=None, job_type=None, **kwargs):
        if not _has_group(ADMIN, PLANNER, DISPATCHER):
            raise request.not_found()

        job_type = job_type if job_type in ('service', 'project') else 'all'
        monday = _parse_monday(week)
        days = _week_days(monday)

        domain = [
            ('company_id', '=', request.env.company.id),
            ('planned_date', '>=', days[0]),
            ('planned_date', '<=', days[-1]),
        ]
        if job_type != 'all':
            domain.append(('job_type', '=', job_type))
        jobs = request.env['brekupa.job'].search(domain)
        engineer_users = jobs.engineer_ids
        profiles = request.env['brekupa.engineer.profile'].sudo().search(
            [('user_id', 'in', engineer_users.ids)])
        color_by_user = {p.user_id.id: p.board_color for p in profiles}
        engineers = [
            {'id': u.id, 'name': u.name, 'color': color_by_user.get(u.id, '#3B82F6')}
            for u in engineer_users
        ]
        job_dicts = [self._job_to_planner_dict(job) for job in jobs]
        rows = _group_planner_rows(job_dicts, engineers, days)

        snapshot = request.env['brekupa.board.snapshot'].sudo()._get_or_create_for_company(request.env.company)

        return request.render('brekupa_planner.planner_page', {
            'rows': rows,
            'jobs': job_dicts,
            'days': list(zip(days, [WEEKDAY_LABELS[d.weekday()] for d in days])),
            'job_type': job_type,
            'week_iso': monday.isoformat(),
            'prev_week': (monday - datetime.timedelta(days=7)).isoformat(),
            'next_week': (monday + datetime.timedelta(days=7)).isoformat(),
            'date_from': days[0].isoformat(),
            'date_to': days[-1].isoformat(),
            'can_publish': _has_group(ADMIN, PLANNER),
            'published_at': snapshot.published_at,
            'format_float_time': _format_float_time,
        })

    @http.route('/brekupa/engineer', type='http', auth='user', website=False)
    def engineer_page(self, **kwargs):
        if not _has_group(ADMIN, PLANNER, ENGINEER):
            raise request.not_found()

        jobs = request.env['brekupa.job'].search([
            ('engineer_ids', 'in', [request.env.uid]),
            ('company_id', '=', request.env.company.id),
        ])
        today = fields.Date.context_today(request.env.user)
        today_jobs = jobs.filtered(lambda j: j.planned_date == today)
        upcoming_jobs = jobs.filtered(lambda j: j.planned_date and j.planned_date > today)
        today_jobs = today_jobs.sorted(key=lambda j: (j.planned_date, j.planned_start))
        upcoming_jobs = upcoming_jobs.sorted(key=lambda j: (j.planned_date, j.planned_start))

        return request.render('brekupa_planner.engineer_page', {
            'today_jobs': [self._job_to_engineer_dict(job) for job in today_jobs],
            'upcoming_jobs': [self._job_to_engineer_dict(job) for job in upcoming_jobs],
            'format_float_time': _format_float_time,
        })

    @http.route('/brekupa/warehouse', type='http', auth='user', website=False)
    def warehouse_page(self, **kwargs):
        if not _has_group(ADMIN, WAREHOUSE):
            raise request.not_found()

        snapshot = request.env['brekupa.board.snapshot'].sudo()._get_or_create_for_company(request.env.company)
        rows = (snapshot.data or {}).get('warehouse', [])
        line_ids = [line['id'] for row in rows for line in row['lines']]
        lines = request.env['brekupa.job.equipment.line'].sudo().browse(line_ids).exists()
        picked_by_id = {line.id: line.picked for line in lines}
        for row in rows:
            for line in row['lines']:
                line['picked'] = picked_by_id.get(line['id'], False)

        return request.render('brekupa_planner.warehouse_page', {
            'rows': rows,
            'published_at': snapshot.published_at,
        })

    # ---------------------------------------------------------------
    # planner board data
    # ---------------------------------------------------------------

    @http.route('/brekupa/planner/data', type='json', auth='user')
    def planner_data(self, date_from=None, date_to=None, job_type=None, **kwargs):
        _require_group(ADMIN, PLANNER, DISPATCHER)
        domain = [('company_id', '=', request.env.company.id)]
        if date_from:
            domain.append(('planned_date', '>=', date_from))
        if date_to:
            domain.append(('planned_date', '<=', date_to))
        if job_type:
            domain.append(('job_type', '=', job_type))
        jobs = request.env['brekupa.job'].search(domain)
        engineers = jobs.engineer_ids
        profiles = request.env['brekupa.engineer.profile'].sudo().search([('user_id', 'in', engineers.ids)])
        color_by_user = {p.user_id.id: p.board_color for p in profiles}
        return {
            'can_publish': _has_group(ADMIN, PLANNER),
            'engineers': [
                {'id': u.id, 'name': u.name, 'color': color_by_user.get(u.id, '#3B82F6')}
                for u in engineers
            ],
            'jobs': [self._job_to_planner_dict(job) for job in jobs],
        }

    @staticmethod
    def _job_to_planner_dict(job):
        return {
            'id': job.id,
            'name': job.name,
            'job_type': job.job_type,
            'partner': job.partner_id.name or '',
            'city': job.city or '',
            'problem': job.problem_description or '',
            'date': job.planned_date.isoformat() if job.planned_date else False,
            'start': job.planned_start,
            'duration': job.planned_duration,
            'engineer_ids': job.engineer_ids.ids,
            'state': job.state,
            'state_color': job.state_color,
            'state_icon': job.state_icon,
            'state_label': job.state_label,
            'state_reason': job.state_reason or '',
            'is_published': job.is_published,
            'equipment': [
                {
                    'id': line.id,
                    'name': line.equipment_id.name,
                    'qty': line.qty,
                    'confirmed_by_planner': line.confirmed_by_planner,
                }
                for line in job.equipment_line_ids
            ],
        }

    @http.route('/brekupa/planner/confirm_equipment', type='json', auth='user')
    def confirm_equipment(self, line_id, confirmed, **kwargs):
        _require_group(ADMIN, PLANNER)
        line = request.env['brekupa.job.equipment.line'].browse(int(line_id))
        line.write({'confirmed_by_planner': bool(confirmed)})
        return {'ok': True}

    @http.route('/brekupa/planner/publish', type='json', auth='user')
    def publish(self, date_from, date_to, **kwargs):
        _require_group(ADMIN, PLANNER)
        snapshot = request.env['brekupa.board.snapshot']._get_or_create_for_company(request.env.company)
        snapshot.action_publish(date_from, date_to)
        return {'published_at': snapshot.published_at.isoformat() if snapshot.published_at else False}

    # ---------------------------------------------------------------
    # engineer app data
    # ---------------------------------------------------------------

    @http.route('/brekupa/engineer/data', type='json', auth='user')
    def engineer_data(self, **kwargs):
        jobs = request.env['brekupa.job'].search([
            ('engineer_ids', 'in', [request.env.uid]),
            ('company_id', '=', request.env.company.id),
        ])
        return {'jobs': [self._job_to_engineer_dict(job) for job in jobs]}

    @staticmethod
    def _job_to_engineer_dict(job):
        return {
            'id': job.id,
            'name': job.name,
            'job_type': job.job_type,
            'partner': job.partner_id.name or '',
            'city': job.city or '',
            'phone': job.phone or '',
            'problem': job.problem_description or '',
            'date': job.planned_date.isoformat() if job.planned_date else False,
            'start': job.planned_start,
            'duration': job.planned_duration,
            'state': job.state,
            'state_color': job.state_color,
            'state_icon': job.state_icon,
            'state_label': job.state_label,
            'state_reason': job.state_reason or '',
            'notes': job.notes or '',
            'warranty': job.warranty,
            'return_flag': job.return_flag,
            'mandaat_amount': job.mandaat_amount,
            'kilometers': job.kilometers,
            'equipment': [
                {
                    'id': line.id,
                    'name': line.equipment_id.name,
                    'qty': line.qty,
                    'confirmed_by_planner': line.confirmed_by_planner,
                }
                for line in job.equipment_line_ids
            ],
        }

    @http.route('/brekupa/engineer/update_job', type='json', auth='user')
    def engineer_update_job(self, job_id, vals, **kwargs):
        job = request.env['brekupa.job'].search([
            ('id', '=', int(job_id)),
            ('engineer_ids', 'in', [request.env.uid]),
        ], limit=1)
        if not job:
            raise AccessError(_("Job not found."))
        allowed = {'state', 'state_reason', 'notes'}
        job.write({key: value for key, value in vals.items() if key in allowed})
        return {'ok': True}

    # ---------------------------------------------------------------
    # warehouse board data - only ever reads the frozen publish snapshot,
    # never live brekupa.job/brekupa.job.equipment.line fields, and only
    # returns job reference + equipment + qty (no customer/problem data).
    # ---------------------------------------------------------------

    @http.route('/brekupa/warehouse/data', type='json', auth='user')
    def warehouse_data(self, **kwargs):
        _require_group(ADMIN, WAREHOUSE)
        snapshot = request.env['brekupa.board.snapshot'].sudo()._get_or_create_for_company(request.env.company)
        rows = (snapshot.data or {}).get('warehouse', [])
        line_ids = [line['id'] for row in rows for line in row['lines']]
        lines = request.env['brekupa.job.equipment.line'].sudo().browse(line_ids).exists()
        picked_by_id = {line.id: line.picked for line in lines}
        for row in rows:
            for line in row['lines']:
                line['picked'] = picked_by_id.get(line['id'], False)
        return {
            'published_at': snapshot.published_at.isoformat() if snapshot.published_at else False,
            'jobs': rows,
        }

    @http.route('/brekupa/warehouse/pick', type='json', auth='user')
    def warehouse_pick(self, line_id, picked, **kwargs):
        _require_group(ADMIN, WAREHOUSE)
        line = request.env['brekupa.job.equipment.line'].sudo().browse(int(line_id)).exists()
        if not line:
            raise AccessError(_("Equipment line not found."))
        line.write({'picked': bool(picked)})
        return {'ok': True}
