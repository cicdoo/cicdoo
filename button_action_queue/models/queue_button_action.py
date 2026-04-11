# -*- coding: utf-8 -*-
import base64
import json
import logging
import mimetypes
import threading
import traceback
from urllib.parse import parse_qs, urlparse

import odoo
from odoo import api, fields, models, _
from odoo.api import call_kw

_logger = logging.getLogger(__name__)

# ── Concurrency control ─────────────────────────────────────────────────────
# Limits the number of background actions running at the same time.
# Configured via ir.config_parameter "button_action_queue.max_workers" (default 1).
# Value is read once on first use; restart the server to pick up changes.
_worker_semaphore = None
_semaphore_init_lock = threading.Lock()


def _get_worker_semaphore(dbname):
    global _worker_semaphore
    if _worker_semaphore is not None:
        return _worker_semaphore
    with _semaphore_init_lock:
        if _worker_semaphore is not None:
            return _worker_semaphore
        max_workers = 1
        try:
            reg = odoo.registry(dbname)
            with reg.cursor() as cr:
                env = api.Environment(cr, odoo.SUPERUSER_ID, {})
                max_workers = int(env['ir.config_parameter'].get_param(
                    'button_action_queue.max_workers', '1'
                ))
                max_workers = max(1, max_workers)
        except Exception:
            _logger.warning('Could not read max_workers parameter, defaulting to 1')
        _worker_semaphore = threading.Semaphore(max_workers)
        _logger.info('Action queue worker semaphore initialised with max_workers=%d', max_workers)
        return _worker_semaphore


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


def _process_item_in_thread(dbname, queue_item_id):
    """Run one queued item in an isolated cursor from a background thread.

    Acquires the global worker semaphore before processing so that at most
    ``button_action_queue.max_workers`` items run concurrently.
    """
    sem = _get_worker_semaphore(dbname)
    sem.acquire()
    try:
        reg = odoo.registry(dbname)
        with reg.cursor() as cr:
            env = api.Environment(cr, odoo.SUPERUSER_ID, {})
            item = env['queue.button.action'].browse(queue_item_id)
            if not item.exists() or item.state != 'pending':
                return
            item._execute_item()
            cr.commit()
    except Exception:
        _logger.exception('Threaded processing failed for queue item %s', queue_item_id)
    finally:
        sem.release()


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
        thread = threading.Thread(
            target=_process_item_in_thread,
            args=(self.env.cr.dbname, queue_item_id),
            name=f'button_action_queue_{queue_item_id}',
            daemon=True,
        )
        thread.start()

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
            self.env.cr.rollback()
            self.sudo().write({
                'state': 'failed',
                'error_message': err,
                'progress': 0,
                'progress_message': False,
            })
            self._notify_failure(err)

    def _run_method(self):
        """Reproduce the original RPC call under the requesting user.

        Injects ``queue_action_id`` into the context so the executing method
        can optionally call :meth:`update_progress` to report progress::

            queue_id = self.env.context.get('queue_action_id')
            if queue_id:
                self.env['queue.button.action'].browse(queue_id).update_progress(50, "Halfway")
        """
        ctx = dict(self.env.context, queue_action_id=self.id)
        env = self.env(user=self.user_id.id, context=ctx)
        if self.queue_type == 'server_action' and self.server_action_id:
            ctx = json.loads(self.context_json) if self.context_json else {}
            action = env['ir.actions.server'].with_context(**ctx).browse(self.server_action_id.id)
            return action.run()
        args = json.loads(self.args_json) if self.args_json else []
        kwargs = json.loads(self.kwargs_json) if self.kwargs_json else {}
        return call_kw(env[self.model_name], self.action_name, args, kwargs)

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
        """Render the report described by *action* and save it as an ir.attachment."""
        report_name = action.get('report_name')
        if not report_name:
            return

        # Resolve res_ids from action or fall back to the original call args
        res_ids = (
            action.get('res_ids')
            or action.get('context', {}).get('active_ids')
            or []
        )
        if not res_ids:
            try:
                args = json.loads(self.args_json) if self.args_json else []
                res_ids = args[0] if args else []
            except Exception:
                res_ids = []

        try:
            report = self.env['ir.actions.report']._get_report_from_name(report_name)
            if not report:
                _logger.warning('Report not found: %s', report_name)
                return

            # _render is @api.model: first arg is report_ref, not called on record
            content, file_ext = self.env['ir.actions.report'].sudo()._render(
                report_name, res_ids, data=action.get('data')
            )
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
        produced by wizards that store the file in a Binary field and return a
        download URL instead of going through ir.actions.report.
        """
        url = action.get('url', '')
        try:
            parsed = urlparse(url)
            # Support both /web/content/<id> and /web/content/?...
            params = parse_qs(parsed.query)
            model = (params.get('model') or [None])[0]
            rec_id = (params.get('id') or [None])[0]
            field = (params.get('field') or [None])[0]
            filename_field = (params.get('filename_field') or [None])[0]

            if not (model and rec_id and field):
                _logger.debug('act_url result has no parseable model/id/field — skipping: %s', url)
                return

            record = self.env[model].sudo().browse(int(rec_id))
            if not record.exists():
                _logger.warning('act_url record %s(%s) no longer exists', model, rec_id)
                return

            binary_data = getattr(record, field, None)
            if not binary_data:
                _logger.warning('act_url field %s on %s(%s) is empty', field, model, rec_id)
                return

            filename = (getattr(record, filename_field, None) if filename_field else None) or f'report_{self.id}'
            mimetype, _ = mimetypes.guess_type(filename)
            mimetype = mimetype or 'application/octet-stream'

            # fields.Binary ORM reads return already-base64-encoded data.
            # bytes → decode to str; str → use as-is. Never re-encode.
            if isinstance(binary_data, bytes):
                datas = binary_data.decode()
            else:
                datas = binary_data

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
