# -*- coding: utf-8 -*-
import json
import logging

from odoo import _
from odoo.http import request
from odoo.addons.web.controllers.action import Action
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


class ActionQueued(Action):
    """Extends the standard Action controller to intercept /web/action/run
    calls for server actions configured for background queuing."""

    def run(self, action_id, context=None):
        """Check whether the server action is configured for background queuing.

        If yes: create a queue.button.action record and return an
        ``ir.actions.client`` notification so the user gets immediate feedback.

        If no: fall through to the standard synchronous execution.
        """
        Config = request.env['button.action.queue']
        if Config.is_server_action_queued(action_id):
            Queue = request.env['queue.button.action'].sudo()
            server_action = request.env['ir.actions.server'].browse(action_id)
            action_label = server_action.name or str(action_id)

            existing = Queue.search([
                ('queue_type', '=', 'server_action'),
                ('server_action_id', '=', action_id),
                ('state', 'in', ('pending', 'running')),
            ], limit=1)

            if existing:
                _logger.info(
                    'Duplicate queue skipped: server action %s already %s (queue id=%s)',
                    action_id, existing.state, existing.id,
                )
                return {
                    'type': 'ir.actions.client',
                    'tag': 'display_notification',
                    'params': {
                        'title': _('Already Queued'),
                        'message': _(
                            'The action "%(action)s" is already %(state)s in the background queue.',
                            action=action_label,
                            state=existing.state,
                        ),
                        'type': 'warning',
                        'sticky': False,
                    },
                }

            context_json = json.dumps(context) if context else False
            queue_item = Queue.create({
                'queue_type': 'server_action',
                'server_action_id': action_id,
                'action_name': action_label,
                'model_name': server_action.model_id.model or False,
                'context_json': context_json,
                'user_id': request.env.uid,
            })
            queue_item.action_process_async()
            _logger.info(
                'Queued server action: %s (queue id=%s, user=%s)',
                action_id, queue_item.id, request.env.uid,
            )
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Action Queued'),
                    'message': _(
                        'The action "%(action)s" is being processed in the background. '
                        'You will be notified when it completes.',
                        action=action_label,
                    ),
                    'type': 'info',
                    'sticky': False,
                    'next': {'type': 'ir.actions.act_window_close'},
                },
            }

        return super().run(action_id, context=context)
