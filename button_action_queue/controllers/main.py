# -*- coding: utf-8 -*-
import json
import logging

from odoo import _
from odoo.http import request
from odoo.addons.web.controllers.dataset import DataSet

_logger = logging.getLogger(__name__)


class DataSetQueued(DataSet):
    """Extends the standard DataSet controller to intercept button calls that
    are configured to run in the background."""

    def call_button(self, model, method, args, kwargs, path=None):
        """Check whether (model, method) is configured for background queuing.

        If yes: create a queue.button.action record and return an
        ``ir.actions.client`` notification so the user gets immediate feedback.

        If no: fall through to the standard synchronous execution.
        """
        Config = request.env['button.action.queue']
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

        return super().call_button(model, method, args, kwargs, path=path)
