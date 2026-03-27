# -*- coding: utf-8 -*-
import base64
import json
import logging
import threading
import traceback
import urllib.parse

import odoo
from odoo import api, fields, models, _
from odoo.api import call_kw

_logger = logging.getLogger(__name__)

_REPORT_MIME_TYPES = {
    'pdf':  'application/pdf',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'xls':  'application/vnd.ms-excel',
    'csv':  'text/csv',
    'html': 'text/html',
    'text': 'text/plain',
    'txt':  'text/plain',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
}


def _process_item_in_thread(dbname, queue_item_id):
    """Module-level thread target — opens a fresh cursor to execute the item."""
    reg = odoo.registry(dbname)
    with reg.cursor() as cr:
        env = api.Environment(cr, odoo.SUPERUSER_ID, {})
        item = env['queue.button.action'].browse(queue_item_id)
        item._execute_item()
        cr.commit()


class QueueButtonAction(models.Model):
    """Stores button-triggered method calls that should be processed in the
    background by the scheduled action or a dedicated thread."""

    _name = 'queue.button.action'
    _description = 'Queue Button Action'
    _order = 'create_date desc'

    # ── Call parameters ──────────────────────────────────────────────────────
    model_name = fields.Char(string='Model', required=True, readonly=True)
    action_name = fields.Char(string='Action', required=True, readonly=True)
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
    user_id = fields.Many2one(
        'res.users',
        string='Requested By',
        required=True,
        readonly=True,
        default=lambda self: self.env.user,
        ondelete='cascade',
    )
    error_message = fields.Text(string='Error Details', readonly=True)
    attachment_ids = fields.Many2many(
        'ir.attachment',
        'queue_button_action_attachment_rel',
        'queue_action_id',
        'attachment_id',
        string='Generated Files',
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

    # ── Async dispatch ────────────────────────────────────────────────────────
    def action_process_async(self):
        """Spawn a daemon thread to execute this queue item immediately."""
        self.ensure_one()
        thread = threading.Thread(
            target=_process_item_in_thread,
            args=(self.env.cr.dbname, self.id),
            daemon=True,
        )
        thread.start()

    # ── Cron entry point ─────────────────────────────────────────────────────
    @api.model
    def _process_queue(self):
        """Fallback: called by the scheduled action to catch any items that
        missed their thread dispatch."""
        pending = self.search(
            [('state', '=', 'pending')],
            order='create_date asc',
            limit=10,
        )
        for item in pending:
            item._execute_item()

    # ── Execution ────────────────────────────────────────────────────────────
    def _execute_item(self):
        self.ensure_one()
        self.sudo().write({'state': 'running'})
        self.env.cr.commit()  # noqa: WPS420 – intentional mid-method commit

        try:
            result = self._run_method()
            reload_required = self._process_action_result(result)
            self.sudo().write({'state': 'done', 'error_message': False})
            self._notify_success(reload_required=reload_required)
        except Exception:
            err = traceback.format_exc()
            _logger.error('Queue button action %s failed:\n%s', self.id, err)
            self.env.cr.rollback()
            self.sudo().write({'state': 'failed', 'error_message': err})
            self._notify_failure(err)

    def _run_method(self):
        """Reproduce the original RPC call under the requesting user and
        return the action result."""
        args = json.loads(self.args_json) if self.args_json else []
        kwargs = json.loads(self.kwargs_json) if self.kwargs_json else {}
        env = self.env(user=self.user_id.id)
        return call_kw(env[self.model_name], self.action_name, args, kwargs)

    # ── Result processing ─────────────────────────────────────────────────────
    def _process_action_result(self, result):
        """Process the return value of the queued method.

        Returns True if the client needs a full page reload (e.g. module
        install/uninstall/upgrade), False otherwise."""
        if not isinstance(result, dict):
            return False
        action_type = result.get('type')
        if action_type == 'ir.actions.report':
            self._generate_report_attachment(result)
        elif action_type == 'ir.actions.act_url':
            self._handle_act_url_result(result)
        elif action_type == 'ir.actions.client' and result.get('tag') == 'reload':
            return True
        return False

    def _generate_report_attachment(self, action):
        report_name = action.get('report_name')
        if not report_name:
            return

        args = json.loads(self.args_json) if self.args_json else []
        res_ids = (
            action.get('res_ids')
            or action.get('context', {}).get('active_ids')
            or (args[0] if args else [])
        )
        data = action.get('data')

        try:
            content, ext = self.env['ir.actions.report']._render(
                report_name, res_ids, data=data
            )
        except Exception:
            _logger.warning(
                'Could not render report %s for queue action %s',
                report_name, self.id, exc_info=True,
            )
            return

        mime = _REPORT_MIME_TYPES.get(ext, 'application/octet-stream')
        fname = '%s.%s' % (report_name.replace('.', '_'), ext)
        attachment = self.env['ir.attachment'].sudo().create({
            'name': fname,
            'type': 'binary',
            'datas': base64.b64encode(content).decode(),
            'mimetype': mime,
        })
        self.sudo().write({'attachment_ids': [(4, attachment.id)]})

    def _handle_act_url_result(self, action):
        url = action.get('url', '')
        parsed = urllib.parse.urlparse(url)
        params = urllib.parse.parse_qs(parsed.query)

        model = (params.get('model') or [None])[0]
        rec_id = (params.get('id') or [None])[0]
        field = (params.get('field') or [None])[0]
        filename_field = (params.get('filename_field') or [None])[0]

        if not (model and rec_id and field):
            return

        try:
            rec_id = int(rec_id)
            record = self.env[model].sudo().browse(rec_id)
            raw = record[field]
            if isinstance(raw, bytes):
                datas = raw.decode()
            else:
                datas = raw  # already a base64 string

            fname = record[filename_field] if filename_field else '%s_%s' % (model, rec_id)
            attachment = self.env['ir.attachment'].sudo().create({
                'name': fname,
                'type': 'binary',
                'datas': datas,
            })
            self.sudo().write({'attachment_ids': [(4, attachment.id)]})
        except Exception:
            _logger.warning(
                'Could not handle act_url result for queue action %s',
                self.id, exc_info=True,
            )

    # ── Notifications ─────────────────────────────────────────────────────────
    def _notify_success(self, reload_required=False):
        attachments = self.sudo().attachment_ids
        base_msg = _(
            'The background action "%(action)s" on %(model)s has finished successfully.',
            action=self.action_name,
            model=self.model_name,
        )
        if reload_required:
            base_msg = '%s %s' % (base_msg, _('Please reload the page to apply changes.'))

        reload_link = [{'name': _('Reload Page'), 'url': '/web', 'reload': True}] if reload_required else []

        links = reload_link[:]
        if attachments:
            base_url = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
            links += [
                {
                    'name': att.name,
                    'url': '%s/web/content/%s?download=true' % (base_url, att.id),
                }
                for att in attachments
            ]

        self._send_bus_notification(
            notification_type='success',
            title=_('Action Completed'),
            message=base_msg,
            links=links if links else None,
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
            partner = self.user_id.partner_id
            if links:
                self.env['bus.bus'].sudo()._sendone(
                    partner,
                    'queue_action_notification',
                    {
                        'type': notification_type,
                        'title': title,
                        'message': message,
                        'sticky': True,
                        'links': links,
                    },
                )
            else:
                self.env['bus.bus'].sudo()._sendone(
                    partner,
                    'simple_notification',
                    {
                        'type': notification_type,
                        'title': title,
                        'message': message,
                        'sticky': True,
                    },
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
            email_values = {}
            if success:
                attachments = self.sudo().attachment_ids
                if attachments:
                    email_values['attachment_ids'] = [(4, att.id) for att in attachments]
            template.sudo().with_context(success=success).send_mail(
                self.id, force_send=True, raise_exception=False,
                email_values=email_values if email_values else None,
            )
        except Exception:
            _logger.warning(
                'Could not send email notification for queue action %s', self.id,
                exc_info=True,
            )
