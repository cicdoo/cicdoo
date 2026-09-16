# -*- coding: utf-8 -*-
import json
import logging
import traceback

from odoo import api, fields, models, _
from odoo.exceptions import AccessError
from odoo.service.model import call_kw

_logger = logging.getLogger(__name__)


class QueueButtonAction(models.Model):
    """Stores button-triggered method calls that should be processed in the
    background by the scheduled action (``ir_cron_process_queue_button_action``)."""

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

    # ── Create: authorise, then leave pending for the cron ───────────────────
    @api.model_create_multi
    def create(self, vals_list):
        # Only (model, action) pairs an administrator explicitly configured for
        # background queuing may ever be enqueued. This is enforced here — not
        # just in the controller — so a direct ORM/RPC create (e.g. by a system
        # user, or any future caller) cannot smuggle in an arbitrary method.
        # Combined with the ACL (create is system-only) and user_id being set
        # from the authenticated session in the controller, this closes the
        # "run any method as any user" escalation.
        Config = self.env['button.action.queue'].sudo()
        for vals in vals_list:
            if not Config.is_queued(vals.get('model_name'), vals.get('action_name')):
                raise AccessError(_(
                    'The action "%(action)s" on %(model)s is not configured for '
                    'background queuing.',
                    action=vals.get('action_name'),
                    model=vals.get('model_name'),
                ))
        # No mid-request commit and no thread dispatch: new rows stay 'pending'
        # and are picked up by _process_queue() on the next cron tick.
        return super().create(vals_list)

    # ── Execution (driven by ir.cron) ────────────────────────────────────────
    @api.model
    def _get_batch_size(self):
        return max(1, int(self.env['ir.config_parameter'].sudo().get_param(
            'button_action_queue.batch_size', '10')))

    @api.model
    def _process_queue(self):
        """Cron entry point: run a bounded batch of pending items in-process.

        Each item is isolated by _execute_item()'s own try/except and per-item
        commit, so one failure neither aborts the batch nor blocks the next tick.
        Bounded by _get_batch_size() so a burst of queued actions can never
        exhaust workers/connections (the previous design spawned one unbounded
        daemon thread + DB connection per item).
        """
        pending = self.search(
            [('state', '=', 'pending')], order='create_date asc', limit=self._get_batch_size())
        for item in pending:
            item._execute_item()

    def _execute_item(self):
        self.ensure_one()
        self.sudo().write({'state': 'running'})
        self.env.cr.commit()  # noqa: WPS420 – isolate this item's outcome

        try:
            self._run_method()
            self.sudo().write({'state': 'done', 'error_message': False})
            self._notify_success()
        except Exception:
            err = traceback.format_exc()
            _logger.error('Queue button action %s failed:\n%s', self.id, err)
            self.env.cr.rollback()
            self.sudo().write({'state': 'failed', 'error_message': err})
            self._notify_failure(err)

    def _run_method(self):
        """Reproduce the original RPC call under the requesting user.

        The env is rebound to ``user_id`` so ``call_kw`` re-applies that user's
        ACLs and record rules — the action runs with exactly the privileges the
        requester had at click time, never as the cron's superuser.
        """
        args = json.loads(self.args_json) if self.args_json else []
        kwargs = json.loads(self.kwargs_json) if self.kwargs_json else {}
        env = self.env(user=self.user_id.id)
        call_kw(env[self.model_name], self.action_name, args, kwargs)

    # ── Notifications ─────────────────────────────────────────────────────────
    def _notify_success(self):
        self._send_bus_notification(
            notification_type='success',
            title=_('Action Completed'),
            message=_(
                'The background action "%(action)s" on %(model)s has finished successfully.',
                action=self.action_name,
                model=self.model_name,
            ),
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
            'button_action_queue.email_template_action_result',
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
