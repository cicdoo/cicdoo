# -*- coding: utf-8 -*-
import json
import logging
import traceback

from odoo import api, fields, models, _
from odoo.service.model import call_kw

_logger = logging.getLogger(__name__)


class QueueButtonAction(models.Model):
    """Stores button-triggered method calls that should be processed in the
    background by the scheduled action."""

    _name = 'queue.button.action'
    _description = 'Queue Button Action'
    _order = 'create_date desc'

    # ── Call parameters ──────────────────────────────────────────────────────
    model_name = fields.Char(string='Model', required=True, readonly=True)
    method_name = fields.Char(string='Method', required=True, readonly=True)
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

    # ── Cron entry point ─────────────────────────────────────────────────────
    @api.model
    def _process_queue(self):
        """Called by the scheduled action. Processes pending items one at a
        time so that a failure in one does not affect the others."""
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
        # Mark as running immediately so the next cron pass skips it.
        self.sudo().write({'state': 'running'})
        self.env.cr.commit()  # noqa: WPS420 – intentional mid-method commit

        try:
            self._run_method()
            self.sudo().write({'state': 'done', 'error_message': False})
            self._notify_success()
        except Exception:
            err = traceback.format_exc()
            _logger.error(
                'Queue button action %s failed:\n%s', self.id, err
            )
            self.sudo().write({'state': 'failed', 'error_message': err})
            self._notify_failure(err)

    def _run_method(self):
        """Reproduce the original RPC call under the requesting user."""
        args = json.loads(self.args_json) if self.args_json else []
        kwargs = json.loads(self.kwargs_json) if self.kwargs_json else {}
        env = self.env(user=self.user_id.id)
        call_kw(env[self.model_name], self.method_name, args, kwargs)

    # ── Notifications ─────────────────────────────────────────────────────────
    def _notify_success(self):
        self._send_bus_notification(
            notification_type='success',
            title=_('Action Completed'),
            message=_(
                'The background action "%(method)s" on %(model)s has finished successfully.',
                method=self.method_name,
                model=self.model_name,
            ),
        )
        self._send_email(success=True)

    def _notify_failure(self, error):
        self._send_bus_notification(
            notification_type='danger',
            title=_('Action Failed'),
            message=_(
                'The background action "%(method)s" on %(model)s has failed. Check the queue log for details.',
                method=self.method_name,
                model=self.model_name,
            ),
        )
        self._send_email(success=False)

    def _send_bus_notification(self, notification_type, title, message):
        try:
            self.env['bus.bus'].sudo()._sendone(
                self.user_id.partner_id,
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
            'queue_button_action.email_template_action_result',
            raise_if_not_found=False,
        )
        if not template:
            return
        try:
            template.sudo().with_context(success=success).send_mail(
                self.id, force_send=True, raise_exception=False
            )
        except Exception:
            _logger.warning(
                'Could not send email notification for queue action %s', self.id,
                exc_info=True,
            )
