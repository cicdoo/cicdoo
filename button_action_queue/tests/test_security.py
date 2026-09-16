# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'button_action_queue')
class TestButtonActionQueueSecurity(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ButtonQueue = cls.env['button.action.queue']
        cls.Queue = cls.env['queue.button.action']
        cls.admin_group = cls.env.ref('base.group_system')

        # A regular (non-system) internal user.
        cls.user = cls.env['res.users'].create({
            'name': 'Queue Demo',
            'login': 'queue_demo_user',
            'group_ids': [(6, 0, [cls.env.ref('base.group_user').id])],
        })

        # Configure one (model, action) pair for background queuing.
        cls.partner_model = cls.env['ir.model']._get('res.partner')
        cls.config = cls.ButtonQueue.create({
            'model_id': cls.partner_model.id,
            'action_id': cls.env['model.actions'].create({
                'model_id': cls.partner_model.id,
                'name': 'write',
            }).id,
        })

    def _make_vals(self, model_name='res.partner', action_name='write',
                   args_json='[[1], {}]', user=None):
        return {
            'model_name': model_name,
            'action_name': action_name,
            'args_json': args_json,
            'kwargs_json': '{}',
            'user_id': (user or self.user).id,
        }

    def test_regular_user_cannot_create_queue_row(self):
        """The escalation primitive: a plain user must not be able to create a
        queue.button.action at all (ACL is now system-only)."""
        with self.assertRaises(AccessError):
            self.Queue.with_user(self.user).create(self._make_vals())

    def test_unconfigured_pair_is_rejected(self):
        """Even via sudo, a (model, action) with no active config is refused."""
        with self.assertRaises(AccessError):
            self.Queue.create(self._make_vals(model_name='res.users', action_name='unlink'))

    def test_configured_pair_enqueues_pending(self):
        """A configured pair creates a pending row and does NOT run inline
        (no thread dispatch / no state change at create time)."""
        item = self.Queue.create(self._make_vals())
        self.assertEqual(item.state, 'pending')

    def test_no_thread_dispatch_api(self):
        """Guard against regressing to the unbounded-thread design."""
        self.assertFalse(hasattr(self.Queue, 'action_process_async'))
        self.assertFalse(hasattr(self.Queue, '_dispatch_thread'))
        self.assertFalse(hasattr(self.Queue, '_process_item_in_thread'))

    def test_execution_runs_as_requesting_user_not_superuser(self):
        """The core anti-escalation guarantee: a queued action runs with the
        requester's own privileges (env is rebound to user_id before call_kw).
        A row whose user_id is a non-privileged user cannot grant itself admin,
        even though the cron itself runs as root.

        Exercises _run_method() directly (the method _execute_item wraps) so the
        privilege boundary is tested without _execute_item's per-item commit,
        which the test framework forbids."""
        # Configure res.users.write as queueable for this scenario.
        users_model = self.env['ir.model']._get('res.users')
        self.ButtonQueue.create({
            'model_id': users_model.id,
            'action_id': self.env['model.actions'].create({
                'model_id': users_model.id, 'name': 'write',
            }).id,
        })
        # Forged-style row: user_id is the low-priv user, action would self-grant admin.
        item = self.Queue.create({
            'model_name': 'res.users',
            'action_name': 'write',
            'args_json': '[[%d], {"group_ids": [[4, %d]]}]' % (self.user.id, self.admin_group.id),
            'kwargs_json': '{}',
            'user_id': self.user.id,
        })
        # Runs as the low-priv user, who lacks res.users write access → denied.
        with self.assertRaises(AccessError):
            item._run_method()
        self.user.invalidate_recordset()
        self.assertNotIn(self.admin_group.id, self.user.group_ids.ids)

    def test_process_queue_selects_pending_items(self):
        """The cron entry point picks up pending rows (bounded, in-process — no
        threads). _execute_item is patched out to avoid its per-item commit."""
        item = self.Queue.create(self._make_vals())
        processed = []
        with patch.object(
            type(self.Queue), '_execute_item',
            lambda recs: processed.extend(recs.ids),
        ):
            self.env['queue.button.action']._process_queue()
        self.assertIn(item.id, processed)
