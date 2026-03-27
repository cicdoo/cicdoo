# -*- coding: utf-8 -*-
import json
import logging

from odoo import _, http
from odoo.http import request
from odoo.addons.web.controllers.main import DataSet

_logger = logging.getLogger(__name__)

# These methods manage their own cursor lifecycle (commit + Registry.new + reset)
# and hold a table-level lock on ir_cron for the entire duration.
# Running them from a background thread causes concurrent registry rebuild races
# that result in partial/inconsistent module states.
_SYNC_ONLY_METHODS = frozenset({
    # ir.module.module — all three delegate to _button_immediate_function which
    # acquires ir_cron FOR UPDATE + calls Registry.new(update_module=True) + cr.reset()
    'button_immediate_install',
    'button_immediate_uninstall',
    'button_immediate_upgrade',
    # base.module.upgrade wizard — same pattern: cr.commit + Registry.new + cr.reset
    'upgrade_module',
})


class DataSetQueued(DataSet):
    """Extends the standard DataSet controller to intercept button calls that
    are configured to run in the background."""

    @http.route()
    def call_button(self, model, method, args, kwargs):
        """Check whether (model, method) is configured for background queuing.

        If yes: create a queue.button.action record and return an
        ``ir.actions.client`` notification so the user gets immediate feedback.

        If no: fall through to the standard synchronous execution.
        """
        Config = request.env['button.action.queue']
        if method in _SYNC_ONLY_METHODS:
            if Config.is_queued(model, method):
                _logger.warning(
                    'Queue rule for %s.%s ignored: method manages its own '
                    'cursor and registry lifecycle; running synchronously.',
                    model, method,
                )
            return super().call_button(model, method, args, kwargs)

        if Config.is_queued(model, method):
            args_json = json.dumps(args)
            Queue = request.env['queue.button.action'].sudo()

            existing = Queue.search([
                ('model_name', '=', model),
                ('action_name', '=', method),
                ('args_json', '=', args_json),
                ('state', 'in', ('pending', 'running')),
            ], limit=1)

            if existing:
                _logger.info(
                    'Duplicate queue skipped: %s.%s already %s (queue id=%s)',
                    model, method, existing.state, existing.id,
                )
                return {
                    'type': 'ir.actions.client',
                    'tag': 'display_notification',
                    'params': {
                        'title': _('Already Queued'),
                        'message': _(
                            'The action "%(method)s" is already %(state)s in the background queue.',
                            method=method,
                            state=existing.state,
                        ),
                        'type': 'warning',
                        'sticky': False,
                    },
                }

            queue_item = Queue.create({
                'model_name': model,
                'action_name': method,
                'args_json': args_json,
                'kwargs_json': json.dumps(kwargs),
                'user_id': request.env.uid,
            })
            queue_item.action_process_async()
            _logger.info(
                'Queued button action: %s.%s (queue id=%s, user=%s)',
                model, method, queue_item.id, request.env.uid,
            )
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Action Queued'),
                    'message': _(
                        'The action "%(method)s" is being processed in the background. '
                        'You will be notified when it completes.',
                        method=method,
                    ),
                    'type': 'info',
                    'sticky': False,
                    'next': {'type': 'ir.actions.act_window_close'},
                },
            }

        return super().call_button(model, method, args, kwargs)
