# -*- coding: utf-8 -*-
import json
import logging

from odoo import _
from odoo.exceptions import AccessError, MissingError
from odoo.service.model import get_public_method
from odoo.http import request
from odoo.addons.web.controllers.action import Action
from odoo.addons.web.controllers.dataset import DataSet
from odoo.addons.button_action_queue.models.queue_button_action import _FORBIDDEN_CONTEXT_KEYS

_logger = logging.getLogger(__name__)


def _queued_response(label):
    """Same answer whether a new row was created or an identical one is pending."""
    return {
        'type': 'ir.actions.client',
        'tag': 'display_notification',
        'params': {
            'title': _('Action Queued'),
            'message': _(
                'The action "%(method)s" is being processed in the background. '
                'You will be notified when it completes.',
                method=label,
            ),
            'type': 'info',
            'sticky': False,
            'next': {'type': 'ir.actions.act_window_close'},
        },
    }


def _check_call_access(model, method, args):
    """Run the checks the synchronous path would do before queuing."""
    if model not in request.env:
        raise AccessError(_('Unknown model.'))
    Model = request.env[model]
    get_public_method(Model, method)
    Model.check_access('read')
    if not isinstance(args, list):
        raise AccessError(_('Invalid arguments.'))
    if args and isinstance(args[0], (list, int)) and not isinstance(args[0], bool):
        ids = args[0] if isinstance(args[0], list) else [args[0]]
        if not all(isinstance(i, int) for i in ids):
            raise AccessError(_('Invalid record ids.'))
        records = Model.browse(ids)
        if len(records.exists()) != len(set(ids)):
            raise MissingError(_('Some records no longer exist.'))
        records.check_access('read')


class DataSetQueued(DataSet):
    """Extends the standard DataSet controller to intercept button calls that
    are configured to run in the background."""

    def call_button(self, model, method, args, kwargs, path=None):
        """Queue configured (model, method) calls; otherwise run synchronously."""
        # sudo: the configuration model is restricted to administrators
        Config = request.env['button.action.queue'].sudo()
        if isinstance(model, str) and isinstance(method, str) and Config.is_queued(model, method):
            _check_call_access(model, method, args)
            if not isinstance(kwargs, dict):
                raise AccessError(_('Invalid arguments.'))
            args_json = json.dumps(args)
            # sudo: the user only has read access on queue rows; creation is
            # validated and bound to the current user in the model.
            Queue = request.env['queue.button.action'].sudo()

            existing = Queue.search([
                ('user_id', '=', request.env.uid),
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
                return _queued_response(method)

            Queue._check_user_quota(request.env.uid)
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
            return _queued_response(method)

        return super().call_button(model, method, args, kwargs, path=path)


class ActionQueued(Action):
    """Extends the standard Action controller to intercept /web/action/run
    calls for server actions configured for background queuing."""

    def run(self, action_id, context=None):
        """Queue configured server actions; otherwise run synchronously."""
        # sudo: the configuration model is restricted to administrators
        Config = request.env['button.action.queue'].sudo()
        if (
            isinstance(action_id, int) and not isinstance(action_id, bool)
            and Config.is_server_action_queued(action_id)
        ):
            server_action = request.env['ir.actions.server'].browse(action_id)
            server_action.check_access('read')
            if server_action.groups_id and not (server_action.groups_id & request.env.user.groups_id):
                raise AccessError(_('You are not allowed to run this server action.'))
            if context is not None and not isinstance(context, dict):
                raise AccessError(_('Invalid context.'))
            context = {
                k: v for k, v in (context or {}).items() if k not in _FORBIDDEN_CONTEXT_KEYS
            }
            action_label = server_action.name or str(action_id)

            Queue = request.env['queue.button.action'].sudo()
            existing = Queue.search([
                ('user_id', '=', request.env.uid),
                ('queue_type', '=', 'server_action'),
                ('server_action_id', '=', action_id),
                ('state', 'in', ('pending', 'running')),
            ], limit=1)
            if existing:
                return _queued_response(action_label)

            Queue._check_user_quota(request.env.uid)
            queue_item = Queue.create({
                'queue_type': 'server_action',
                'server_action_id': action_id,
                'action_name': action_label,
                'model_name': server_action.model_id.model or False,
                'context_json': json.dumps(context) if context else False,
                'user_id': request.env.uid,
            })
            queue_item.action_process_async()
            _logger.info(
                'Queued server action: %s (queue id=%s, user=%s)',
                action_id, queue_item.id, request.env.uid,
            )
            return _queued_response(action_label)

        return super().run(action_id, context=context)
