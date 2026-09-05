from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

# Ordered on purpose: dict order drives the state Selection order everywhere
# (board legend, backend list). Each state carries a colour *and* an icon so
# the boards never rely on colour alone (~1 in 12 users can't reliably tell
# red from green).
STATE_INFO = {
    'new': {'color': '#9CA3AF', 'icon': 'bi-circle-fill', 'label': "Nieuw"},
    'scheduled': {'color': '#6B7280', 'icon': 'bi-calendar-event', 'label': "Gepland"},
    'in_progress': {'color': '#2563EB', 'icon': 'bi-play-fill', 'label': "Bezig"},
    'done_green': {'color': '#16A34A', 'icon': 'bi-check-circle-fill', 'label': "Gereed"},
    'done_orange': {'color': '#EA580C', 'icon': 'bi-exclamation-triangle-fill', 'label': "Aandacht nodig"},
    'done_red': {'color': '#DC2626', 'icon': 'bi-x-circle-fill', 'label': "Afgekeurd"},
}

# Fields a plain engineer may touch on their own job through /brekupa/engineer.
# Everything else (schedule, customer, equipment...) stays planner/admin-only,
# enforced here so it holds regardless of which door someone comes in through.
ENGINEER_WRITABLE_FIELDS = {'state', 'state_reason', 'notes'}


class BrekupaJob(models.Model):
    _name = 'brekupa.job'
    _description = 'Brekupa Job'
    _order = 'planned_date, planned_start, id'

    name = fields.Char(required=True, copy=False, default=lambda self: _('New'))
    job_type = fields.Selection(
        [('service', 'Service'), ('project', 'Project')],
        required=True, default='service',
    )
    partner_id = fields.Many2one('res.partner', string="Customer")
    customer_code = fields.Char(string="Customer Code", help="Disambiguates multiple locations of the same customer.")
    city = fields.Char()
    phone = fields.Char()
    problem_description = fields.Text(string="Problem")

    planned_date = fields.Date()
    planned_start = fields.Float(string="Start Time")
    planned_duration = fields.Float(string="Duration (h)", default=1.0)
    engineer_ids = fields.Many2many(
        'res.users', 'brekupa_job_engineer_rel', 'job_id', 'user_id',
        string="Engineers",
        domain=lambda self: [('groups_id', 'in', self.env.ref('brekupa_planner.group_brekupa_engineer').ids)],
    )

    state = fields.Selection(
        [(key, info['label']) for key, info in STATE_INFO.items()],
        default='new', required=True,
    )
    state_reason = fields.Text(string="Reason", help="Required when the job is flagged orange or red.")
    state_color = fields.Char(compute='_compute_state_display')
    state_icon = fields.Char(compute='_compute_state_display')
    state_label = fields.Char(compute='_compute_state_display')

    currency_id = fields.Many2one('res.currency', default=lambda self: self.env.company.currency_id)
    mandaat_amount = fields.Monetary(string="Mandaat", currency_field='currency_id')
    warranty = fields.Boolean(string="Warranty")
    return_flag = fields.Boolean(string="Retour klant")
    kilometers = fields.Float(string="Kilometers")
    notes = fields.Text()

    is_published = fields.Boolean(default=False, copy=False, readonly=True,
                                   help="Set when this job was last included in a board Publish.")
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    active = fields.Boolean(default=True)

    equipment_line_ids = fields.One2many('brekupa.job.equipment.line', 'job_id', string="Equipment")

    @api.depends('state')
    def _compute_state_display(self):
        for job in self:
            info = STATE_INFO.get(job.state, STATE_INFO['new'])
            job.state_color = info['color']
            job.state_icon = info['icon']
            job.state_label = info['label']

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('brekupa.job') or _('New')
        return super().create(vals_list)

    def write(self, vals):
        user = self.env.user
        is_privileged = self.env.su or user.has_group('brekupa_planner.group_brekupa_admin') \
            or user.has_group('brekupa_planner.group_brekupa_planner')
        if not is_privileged and user.has_group('brekupa_planner.group_brekupa_engineer'):
            disallowed = set(vals) - ENGINEER_WRITABLE_FIELDS
            if disallowed:
                raise AccessError(_("You can only update the status, reason and notes of your own jobs."))
        return super().write(vals)

    @api.constrains('state', 'state_reason')
    def _check_state_reason(self):
        for job in self:
            if job.state in ('done_orange', 'done_red') and not job.state_reason:
                raise ValidationError(_("Please provide a reason when marking a job orange or red."))
