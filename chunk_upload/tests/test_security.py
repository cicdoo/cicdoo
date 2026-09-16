# -*- coding: utf-8 -*-
import json

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install', 'chunk_upload')
class TestChunkUploadSecurity(HttpCase):

    def _jsonrpc(self, route, params):
        payload = {'jsonrpc': '2.0', 'method': 'call', 'params': params}
        resp = self.url_open(
            route, data=json.dumps(payload).encode(),
            headers={'Content-Type': 'application/json'})
        return resp

    def test_public_init_on_inaccessible_thread_creates_no_session(self):
        """Unauthenticated init against a thread the caller cannot post on must
        be refused and must not create a session (closes the unauthenticated
        attachment-creation and storage-exhaustion vectors)."""
        Session = self.env['chunk.upload.session']
        before = Session.search_count([])
        partner = self.env['res.partner'].create({'name': 'Chunk Target'})
        # Not authenticated (public user).
        self._jsonrpc('/chunk_upload/init', {
            'filename': 'evil.bin',
            'total_chunks': 1,
            'thread_model': 'res.partner',
            'thread_id': partner.id,
        })
        self.assertEqual(
            Session.search_count([]), before,
            "public init on an inaccessible thread must not create a session")

    def test_public_init_without_thread_creates_no_session(self):
        """Init with no thread target is refused (no anonymous free-for-all)."""
        Session = self.env['chunk.upload.session']
        before = Session.search_count([])
        self._jsonrpc('/chunk_upload/init', {
            'filename': 'evil.bin',
            'total_chunks': 1,
        })
        self.assertEqual(Session.search_count([]), before)

    def test_get_session_info_still_authenticated_and_has_chunk_size(self):
        """The session override must be a proper auth='user' extension that
        returns the chunk size (not the old broken auth='none' 500)."""
        self.authenticate('admin', 'admin')
        resp = self._jsonrpc('/web/session/get_session_info', {})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn('result', body, "get_session_info should return a result for a logged-in user")
        self.assertIn('chunk_upload_chunk_size_mb', body['result'])

    def test_get_session_info_denied_when_anonymous(self):
        """auth='user' is preserved: an anonymous caller is not served.

        This test runs before the authenticated one (alphabetical order) so the
        HttpCase session is anonymous by default — no explicit logout needed.
        """
        resp = self._jsonrpc('/web/session/get_session_info', {})
        body = resp.json()
        # jsonrpc surfaces the session-expired/auth error rather than a result.
        self.assertNotIn('result', body)
