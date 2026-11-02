# -*- coding: utf-8 -*-
import base64
import json
import logging
import mimetypes
import queue
import sys
import threading
import traceback
from urllib.parse import parse_qs, urlparse

import odoo
from odoo import api, fields, models, _
from odoo.api import call_kw
from odoo.exceptions import AccessError, MissingError, UserError, ValidationError
from odoo.service.model import get_public_method

_logger = logging.getLogger(__name__)

# ── Concurrency control ─────────────────────────────────────────────────────
# A fixed pool of daemon worker threads consumes queued item ids, so the number
# of threads is bounded by ``button_action_queue.max_workers`` (default 1) no
# matter how many requests arrive.  The value is read once per server process,
# when the pool is first used; restart the server to pick up changes.  The
# number of pending rows is capped per user (see _check_user_quota).
_work_queue = queue.Queue()
_pool_started = False
_pool_lock = threading.Lock()

# Context keys a queued call must never carry (identity / mode overrides).
_FORBIDDEN_CONTEXT_KEYS = frozenset({
    'uid', 'su', 'queue_action_id', 'active_test', 'install_mode', 'module',
})


def _sanitize_context(ctx):
    if not ctx:
        return {}
    if not isinstance(ctx, dict):
        raise ValidationError(_('The context must be a dictionary.'))
    return {k: v for k, v in ctx.items() if k not in _FORBIDDEN_CONTEXT_KEYS}


def _worker_loop():
    while True:
        dbname, queue_item_id = _work_queue.get()
        try:
            _process_item(dbname, queue_item_id)
        except Exception:
            _logger.exception('Threaded processing failed for queue item %s', queue_item_id)
        finally:
            _work_queue.task_done()


def _ensure_pool(dbname):
    global _pool_started
    if _pool_started:
        return
    with _pool_lock:
        if _pool_started:
            return
        max_workers = 1
        try:
            reg = odoo.registry(dbname)
            with reg.cursor() as cr:
                env = api.Environment(cr, odoo.SUPERUSER_ID, {})
                max_workers = max(1, int(env['ir.config_parameter'].get_param(
                    'button_action_queue.max_workers', '1'
                )))
        except Exception:
            _logger.warning('Could not read max_workers parameter, defaulting to 1')
        for i in range(max_workers):
            threading.Thread(
                target=_worker_loop, name=f'button_action_queue_worker_{i}', daemon=True,
            ).start()
        _pool_started = True
        _logger.info('Action queue worker pool started with max_workers=%d', max_workers)


_REPORT_MIME_TYPES = {
    'pdf': 'application/pdf',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'xls': 'application/vnd.ms-excel',
    'csv': 'text/csv',
    'html': 'text/html',
    'text': 'text/plain',  # returned by _render_qweb_text
    'txt': 'text/plain',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
}


def _process_item(dbname, queue_item_id):
    """Run one queued item in an isolated cursor (called from a pool worker)."""
    reg = odoo.registry(dbname)
    with reg.cursor() as cr:
        env = api.Environment(cr, odoo.SUPERUSER_ID, {})
        # Skip rows another worker is already handling.
        cr.execute(
            "SELECT id FROM queue_button_action WHERE id = %s AND state = 'pending' "
            "FOR UPDATE SKIP LOCKED",
            [queue_item_id],
        )
        if not cr.fetchone():
            return
        item = env['queue.button.action'].browse(queue_item_id)
        item._execute_item()
        cr.commit()


class QueueButtonAction(models.Model):
    """Stores button-triggered method calls that should be processed in the
    background by the scheduled action."""

    _name = 'queue.button.action'
    _description = 'Queue Button Action'
    _order = 'create_date desc'

    # ── Call parameters ──────────────────────────────────────────────────────
    queue_type = fields.Selection(
        [
            ('button', 'Button Method'),
            ('server_action', 'Server Action'),
        ],
        string='Type',
        default='button',
        required=True,
        readonly=True,
    )
    model_name = fields.Char(string='Model', readonly=True)
    action_name = fields.Char(string='Action', readonly=True)
    args_json = fields.Text(
        string='Args (JSON)',
        readonly=True,
        help='Positional arguments serialised as JSON. args[0] contains the record IDs.',
    )
    kwargs_json = fields.Text(
        string='Kwargs (JSON)',
        readonly=True,
        help='Keyword arguments serialised as JSON.',
    )

    # ── Server action parameters ─────────────────────────────────────────────
    server_action_id = fields.Many2one(
        'ir.actions.server',
        string='Server Action',
        readonly=True,
        ondelete='set null',
    )
    context_json = fields.Text(
        string='Context (JSON)',
        readonly=True,
        help='Request context serialised as JSON for server action execution.',
    )

    # ── State tracking ───────────────────────────────────────────────────────
    state = fields.Selection(
        [
            ('pending', 'Pending'),
            ('running', 'Running'),
            ('done', 'Done'),
            ('failed', 'Failed'),
        ],
        string='State',
        default='pending',
        required=True,
        readonly=True,
    )
    progress = fields.Integer(
        string='Progress (%)',
        default=0,
        readonly=True,
        help='Execution progress reported by the action (0–100).',
    )
    progress_message = fields.Char(
        string='Progress Details',
        readonly=True,
        help='Free-text status message updated by the action during execution.',
    )
    user_id = fields.Many2one(
        'res.users',
        string='Requested By',
        required=True,
        readonly=True,
        default=lambda self: self.env.user,
        ondelete='cascade',
    )
    error_message = fields.Text(string='Error Details', readonly=True)
    error_traceback = fields.Text(
        string='Technical Traceback',
        readonly=True,
        groups='base.group_system',
    )

    # ── Generated report attachments ─────────────────────────────────────────
    attachment_ids = fields.Many2many(
        'ir.attachment',
        'queue_button_action_attachment_rel',
        'queue_action_id',
        'attachment_id',
        string='Generated Reports',
        readonly=True,
    )

    # ── Computed display ─────────────────────────────────────────────────────
    record_ids_display = fields.Char(
        string='Record IDs',
        compute='_compute_record_ids_display',
    )

    # ── Validation ───────────────────────────────────────────────────────────
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not self.env.su:
                vals['user_id'] = self.env.uid
            self._validate_call_vals(vals)
        return super().create(vals_list)

    @api.model
    def _validate_call_vals(self, vals):
        """Validate model/method/JSON structure of a queue row before storing it."""
        if vals.get('user_id') == odoo.SUPERUSER_ID:
            raise ValidationError(_('Actions cannot be queued on behalf of the superuser.'))
        queue_type = vals.get('queue_type', 'button')
        model_name = vals.get('model_name')
        if model_name and model_name not in self.env:
            raise ValidationError(_('Unknown model: %s', model_name))
        if queue_type == 'button':
            if not model_name or not vals.get('action_name'):
                raise ValidationError(_('A model and a method are required.'))
            get_public_method(self.env[model_name], vals['action_name'])
        elif queue_type == 'server_action':
            if not self.env['ir.actions.server'].sudo().browse(
                vals.get('server_action_id') or 0
            ).exists():
                raise ValidationError(_('Unknown server action.'))
        for key, expected in (('args_json', list), ('kwargs_json', dict), ('context_json', dict)):
            if vals.get(key):
                try:
                    parsed = json.loads(vals[key])
                except ValueError:
                    raise ValidationError(_('%s is not valid JSON.', key))
                if not isinstance(parsed, expected):
                    raise ValidationError(_('%s has an invalid structure.', key))

    @api.model
    def _check_user_quota(self, user_id=None):
        """Raise if the user already has too many pending/running rows."""
        user_id = user_id or self.env.uid
        try:
            limit = int(self.env['ir.config_parameter'].sudo().get_param(
                'button_action_queue.max_pending_per_user', '20'))
        except (TypeError, ValueError):
            limit = 20
        count = self.sudo().search_count([
            ('user_id', '=', user_id),
            ('state', 'in', ('pending', 'running')),
        ])
        if count >= max(1, limit):
            raise UserError(_('Too many actions are already queued. Please wait for some to finish.'))

    @api.depends('args_json')
    def _compute_record_ids_display(self):
        for rec in self:
            try:
                args = json.loads(rec.args_json) if rec.args_json else []
                rec.record_ids_display = str(args[0]) if args else ''
            except Exception:
                rec.record_ids_display = ''

    # ── Progress reporting ─────────────────────────────────────────────────────

    def update_progress(self, percent, message=None):
        """Update execution progress from within the running action.

        Uses a **separate cursor** so the update is visible immediately to
        other transactions (e.g. the UI polling the queue log).

        :param int percent: Progress percentage (clamped to 0–100).
        :param str message: Optional human-readable status message.

        Usage from an action method::

            queue_id = self.env.context.get('queue_action_id')
            if queue_id:
                queue = self.env['queue.button.action'].browse(queue_id)
                queue.update_progress(50, "Halfway done")
        """
        self.ensure_one()
        percent = max(0, min(100, int(percent)))
        vals = {'progress': percent}
        if message is not None:
            vals['progress_message'] = message
        try:
            reg = odoo.registry(self.env.cr.dbname)
            with reg.cursor() as cr:
                env = api.Environment(cr, odoo.SUPERUSER_ID, {})
                env['queue.button.action'].browse(self.id).write(vals)
                cr.commit()
        except Exception:
            _logger.debug(
                'Could not update progress for queue item %s', self.id,
                exc_info=True,
            )

    # ── Async entry points ───────────────────────────────────────────────────
    @api.model
    def _dispatch_thread(self, queue_item_id):
        dbname = self.env.cr.dbname
        _ensure_pool(dbname)
        _work_queue.put((dbname, queue_item_id))

    def action_process_async(self):
        """Start async processing thread(s) for pending queue records."""
        for item in self.filtered(lambda r: r.state == 'pending'):
            self._dispatch_thread(item.id)

    @api.model
    def _process_queue(self):
        """Backward-compatible hook for previously installed cron records.

        If a legacy cron still calls this method, dispatch pending items to
        threads instead of failing.
        """
        pending = self.search([('state', '=', 'pending')], order='create_date asc', limit=10)
        pending.action_process_async()

    # ── Execution ────────────────────────────────────────────────────────────
    def _execute_item(self):
        self.ensure_one()
        self.sudo().write({'state': 'running'})
        self.env.cr.commit()  # noqa: WPS420 – intentional mid-method commit

        try:
            result = self._run_method()
            self._process_action_result(result)
            self.sudo().write({
                'state': 'done',
                'error_message': False,
                'progress': 100,
                'progress_message': False,
            })
            self._notify_success()
        except Exception:
            err = traceback.format_exc()
            _logger.error('Queue button action %s failed:\n%s', self.id, err)
            exc = sys.exc_info()[1]
            if isinstance(exc, (UserError, ValidationError, AccessError, MissingError)):
                short = str(exc)[:500]
            else:
                short = _('An unexpected error occurred. Contact an administrator.')
            self.env.cr.rollback()
            self.sudo().write({
                'state': 'failed',
                'error_message': short,
                'error_traceback': err,
                'progress': 0,
                'progress_message': False,
            })
            self._notify_failure(err)

    def _run_method(self):
        """Reproduce the original RPC call under the requesting user (no sudo).

        Injects ``queue_action_id`` into the context so the executing method
        can optionally call :meth:`update_progress` to report progress::

            queue_id = self.env.context.get('queue_action_id')
            if queue_id:
                self.env['queue.button.action'].browse(queue_id).update_progress(50, "Halfway")
        """
        user = self.user_id
        if not user or not user.active or user.id == odoo.SUPERUSER_ID:
            raise AccessError(_('The requesting user cannot run queued actions.'))
        Config = self.env['button.action.queue'].sudo()
        if self.queue_type == 'server_action':
            if not (self.server_action_id and Config.is_server_action_queued(self.server_action_id.id)):
                raise AccessError(_('This server action is no longer configured for background queuing.'))
            ctx = _sanitize_context(json.loads(self.context_json) if self.context_json else {})
            ctx['queue_action_id'] = self.id
            env = self.env(user=user.id, context=ctx)
            action = env['ir.actions.server'].browse(self.server_action_id.id)
            action.check_access('read')
            if action.groups_id and not (action.groups_id & env.user.groups_id):
                raise AccessError(_('You are not allowed to run this server action.'))
            return action.run()

        if not Config.is_queued(self.model_name, self.action_name):
            raise AccessError(_('This action is no longer configured for background queuing.'))
        args = json.loads(self.args_json) if self.args_json else []
        kwargs = json.loads(self.kwargs_json) if self.kwargs_json else {}
        if not isinstance(args, list) or not isinstance(kwargs, dict):
            raise ValidationError(_('Invalid stored call arguments.'))
        ctx = _sanitize_context(dict(self.env.context))
        ctx.update(_sanitize_context(kwargs.pop('context', None)))
        ctx['queue_action_id'] = self.id
        kwargs['context'] = ctx
        env = self.env(user=user.id, context=ctx)
        Model = env[self.model_name]
        get_public_method(Model, self.action_name)
        return call_kw(Model, self.action_name, args, kwargs)

    def _process_action_result(self, result):
        """If the action returned a report/download action, render and store it as an attachment."""
        if not isinstance(result, dict):
            return
        action_type = result.get('type', '')
        if action_type == 'ir.actions.report':
            self._generate_report_attachment(result)
        elif action_type == 'ir.actions.act_url':
            self._handle_act_url_result(result)

    def _generate_report_attachment(self, action):
        """Render the report described by *action* as the requesting user and
        save it as an ir.attachment."""
        report_name = action.get('report_name')
        if not report_name:
            return

        # Resolve res_ids from action or fall back to the original call args
        res_ids = (
            action.get('res_ids')
            or (action.get('context') or {}).get('active_ids')
            or []
        )
        if not res_ids:
            try:
                args = json.loads(self.args_json) if self.args_json else []
                res_ids = args[0] if args else []
            except Exception:
                res_ids = []

        try:
            if not isinstance(res_ids, list) or not all(isinstance(i, int) for i in res_ids):
                _logger.warning('Invalid res_ids for report %s on queue item %s', report_name, self.id)
                return
            env = self.env(user=self.user_id.id)
            Report = env['ir.actions.report']
            report = Report._get_report_from_name(report_name)
            if not report:
                _logger.warning('Report not found: %s', report_name)
                return
            if report.groups_id and not (report.groups_id & env.user.groups_id):
                _logger.warning('User %s may not run report %s', env.uid, report_name)
                return
            if report.model and res_ids:
                records = env[report.model].browse(res_ids)
                if len(records.exists()) != len(set(res_ids)):
                    raise MissingError(_('Some report records no longer exist.'))
                records.check_access('read')

            # _render is @api.model: first arg is report_ref, not called on record
            content, file_ext = Report._render(report_name, res_ids, data=action.get('data'))
            mimetype = _REPORT_MIME_TYPES.get(file_ext, 'application/octet-stream')
            filename = f'{report.name}.{file_ext}'

            attachment = self.env['ir.attachment'].sudo().create({
                'name': filename,
                'type': 'binary',
                'datas': base64.b64encode(content).decode(),
                'mimetype': mimetype,
                'res_model': self._name,
                'res_id': self.id,
            })
            self.sudo().write({'attachment_ids': [(4, attachment.id)]})
            _logger.info(
                'Stored report attachment %s (id=%s) for queue item %s',
                filename, attachment.id, self.id,
            )
        except Exception:
            _logger.warning(
                'Could not generate report attachment for queue item %s', self.id,
                exc_info=True,
            )

    def _handle_act_url_result(self, action):
        """Handle ir.actions.act_url results that serve a binary from a model field.

        Supports the /web/content/?model=X&id=Y&field=Z&filename_field=W pattern
        produced by wizards that store the file in a Binary field.  The record
        is read as the requesting user (no sudo) and only records tied to this
        run are accepted: a transient record created by that user, or a record
        of the queued model that was among the call's own record ids.
        """
        url = action.get('url', '')
        try:
            parsed = urlparse(url)
            params = parse_qs(parsed.query)
            model = (params.get('model') or [None])[0]
            rec_id = (params.get('id') or [None])[0]
            field = (params.get('field') or [None])[0]
            filename_field = (params.get('filename_field') or [None])[0]

            if not (model and rec_id and field):
                _logger.debug('act_url result has no parseable model/id/field — skipping: %s', url)
                return

            env = self.env(user=self.user_id.id)
            if model not in env:
                return
            Model = env[model]
            rec_id = int(rec_id)
            if field not in Model._fields or Model._fields[field].type != 'binary':
                _logger.warning('act_url field %s on %s is not a binary field', field, model)
                return
            if filename_field and (
                filename_field not in Model._fields or Model._fields[filename_field].type != 'char'
            ):
                filename_field = None

            record = Model.browse(rec_id).exists()
            if not record:
                _logger.warning('act_url record %s(%s) no longer exists', model, rec_id)
                return
            record.check_access('read')

            if Model._transient:
                allowed = record.create_uid.id == env.uid
            else:
                try:
                    args = json.loads(self.args_json) if self.args_json else []
                    queued_ids = args[0] if args and isinstance(args[0], list) else []
                except Exception:
                    queued_ids = []
                allowed = model == self.model_name and rec_id in queued_ids
            if not allowed:
                _logger.warning(
                    'act_url %s(%s) is not tied to queue item %s — refused', model, rec_id, self.id,
                )
                return

            binary_data = record[field]
            if not binary_data:
                _logger.warning('act_url field %s on %s(%s) is empty', field, model, rec_id)
                return

            filename = (record[filename_field] if filename_field else None) or f'report_{self.id}'
            mimetype, _enc = mimetypes.guess_type(filename)
            mimetype = mimetype or 'application/octet-stream'

            # fields.Binary ORM reads return already-base64-encoded data.
            datas = binary_data.decode() if isinstance(binary_data, bytes) else binary_data

            attachment = self.env['ir.attachment'].sudo().create({
                'name': filename,
                'type': 'binary',
                'datas': datas,
                'mimetype': mimetype,
                'res_model': self._name,
                'res_id': self.id,
            })
            self.sudo().write({'attachment_ids': [(4, attachment.id)]})
            _logger.info(
                'Stored act_url attachment %s (id=%s) for queue item %s',
                filename, attachment.id, self.id,
            )
        except Exception:
            _logger.warning(
                'Could not store act_url attachment for queue item %s (url=%s)',
                self.id, url, exc_info=True,
            )

    # ── Notifications ─────────────────────────────────────────────────────────
    def _notify_success(self):
        message = _(
            'The background action "%(action)s" on %(model)s has finished successfully.',
            action=self.action_name,
            model=self.model_name,
        )
        if self.attachment_ids:
            base_url = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
            links = [
                {
                    'name': att.name,
                    'url': f'{base_url}/web/content/{att.id}?download=true',
                }
                for att in self.attachment_ids
            ]
            self._send_bus_notification(
                notification_type='success',
                title=_('Action Completed'),
                message=message,
                links=links,
            )
        else:
            self._send_bus_notification(
                notification_type='success',
                title=_('Action Completed'),
                message=message,
            )
        self._send_email(success=True)

    def _notify_failure(self, error):
        self._send_bus_notification(
            notification_type='danger',
            title=_('Action Failed'),
            message=_(
                'The background action "%(action)s" on %(model)s has failed. '
                'Check the queue log for details.',
                action=self.action_name,
                model=self.model_name,
            ),
        )
        self._send_email(success=False)

    def _send_bus_notification(self, notification_type, title, message, links=None):
        try:
            if links:
                channel = 'queue_action_notification'
                payload = {
                    'type': notification_type,
                    'title': title,
                    'message': message,
                    'sticky': True,
                    'links': links,
                }
            else:
                channel = 'simple_notification'
                payload = {
                    'type': notification_type,
                    'title': title,
                    'message': message,
                    'sticky': True,
                }
            self.env['bus.bus'].sudo()._sendone(
                self.user_id.partner_id,
                channel,
                payload,
            )
        except Exception:
            _logger.warning(
                'Could not send bus notification for queue action %s', self.id,
                exc_info=True,
            )

    def _send_email(self, success=True):
        template = self.env.ref(
            'button_action_queue.email_template_action_result',
            raise_if_not_found=False,
        )
        if not template:
            return
        try:
            base_url = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
            email_values = {}
            if self.attachment_ids:
                email_values['attachment_ids'] = [(4, att.id) for att in self.attachment_ids]

            mail_id = template.sudo().with_context(
                success=success, base_url=base_url,
            ).send_mail(
                self.id,
                force_send=True,
                raise_exception=False,
                email_values=email_values or None,
            )
            _logger.info('Sent email notification for queue action %s (mail.mail id=%s)', self.id, mail_id)
        except Exception:
            _logger.warning(
                'Could not send email notification for queue action %s', self.id,
                exc_info=True,
            )
