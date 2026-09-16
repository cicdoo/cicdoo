import logging
import os
import shutil

from werkzeug.exceptions import NotFound

from odoo import _, http
from odoo.exceptions import AccessError
from odoo.http import request
from odoo.addons.mail.controllers.thread import ThreadController
from odoo.addons.mail.tools.discuss import add_guest_to_context, Store

_logger = logging.getLogger(__name__)

# Fallback when web.max_file_upload_size is unset (matches Odoo core default).
DEFAULT_MAX_UPLOAD_SIZE = 128 * 1024 * 1024


class ChunkUploadController(ThreadController):
    """Chunked upload endpoints.

    Access is gated exactly like stock /mail/attachment/upload: the caller must
    have 'create' (post) access on the target thread. The check runs at session
    *init* (so an unauthorised caller cannot even create a session or store
    chunks) and again at *finalize* (defence in depth), reusing
    ThreadController._get_thread_with_access_for_post.
    """

    # ── helpers ──────────────────────────────────────────────────────────────
    def _max_upload_size(self):
        value = request.env['ir.config_parameter'].sudo().get_str('web.max_file_upload_size')
        try:
            return int(value) if value else DEFAULT_MAX_UPLOAD_SIZE
        except (TypeError, ValueError):
            return DEFAULT_MAX_UPLOAD_SIZE

    def _max_chunks(self):
        value = request.env['ir.config_parameter'].sudo().get_str(
            'chunk_upload.max_chunks', '100000')
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return 100000

    def _require_post_access(self, thread_model, thread_id, **kwargs):
        """Return the accessible thread or raise NotFound (same contract as mail)."""
        if not thread_model or not thread_id:
            raise NotFound()
        thread = self._get_thread_with_access_for_post(thread_model, thread_id, **kwargs)
        if not thread:
            raise NotFound()
        return thread

    # ── routes ───────────────────────────────────────────────────────────────
    @http.route('/chunk_upload/init', methods=['POST'], type='jsonrpc', auth='public')
    @add_guest_to_context
    def init_session(self, filename, total_chunks, thread_model=None, thread_id=None,
                     is_pending=False, **kwargs):
        """Initialize a chunked upload session after authorising the caller
        against the target thread.

        Returns {session_token: str} or {error: str}.
        """
        if not filename or not total_chunks:
            return {'error': 'filename and total_chunks are required'}
        try:
            total_chunks = int(total_chunks)
        except (TypeError, ValueError):
            return {'error': 'total_chunks must be an integer'}
        if total_chunks < 1:
            return {'error': 'total_chunks must be >= 1'}
        if total_chunks > self._max_chunks():
            return {'error': 'total_chunks exceeds the allowed maximum'}

        # Authorise before creating any DB rows. Raises NotFound if the caller
        # cannot post on the thread — this is what closes both the unauthenticated
        # attachment-creation and the anonymous storage-exhaustion vectors.
        self._require_post_access(thread_model, thread_id, **kwargs)

        session = request.env['chunk.upload.session'].sudo().create({
            'filename': filename,
            'total_chunks': total_chunks,
            'thread_model': thread_model,
            'thread_id': int(thread_id),
            'is_pending': bool(is_pending) and is_pending != 'false',
        })
        return {'session_token': session.session_token}

    @http.route('/chunk_upload/upload', methods=['POST'], type='http', auth='public')
    @add_guest_to_context
    def upload_chunk(self, session_token, chunk_index, ufile, **kwargs):
        """Upload a single chunk (multipart/form-data)."""
        if not session_token:
            return request.make_json_response({'error': 'session_token is required'}, status=400)
        try:
            chunk_index = int(chunk_index)
        except (TypeError, ValueError):
            return request.make_json_response({'error': 'chunk_index must be an integer'}, status=400)

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
            ('state', '=', 'in_progress'),
        ], limit=1)
        if not session:
            return request.make_json_response({'error': 'Invalid or expired session token'}, status=404)

        # Prevent duplicate chunks
        existing = request.env['chunk.upload.chunk'].sudo().search([
            ('session_id', '=', session.id),
            ('chunk_index', '=', chunk_index),
        ], limit=1)
        if existing:
            return request.make_json_response({'error': f'Chunk {chunk_index} already received'}, status=409)

        data = ufile.read()

        # Enforce the assembled-file size limit. Each chunk is a separate request
        # (so Werkzeug's per-request max_content_length never sees the whole
        # file); enforce the cumulative total here instead.
        max_size = self._max_upload_size()
        new_total = (session.total_bytes or 0) + len(data)
        if new_total > max_size:
            session._cleanup_spool()
            session.chunk_ids.unlink()
            session.write({'state': 'failed'})
            return request.make_json_response(
                {'error': 'Upload exceeds the maximum allowed file size'}, status=413)

        os.makedirs(session._spool_dir(), exist_ok=True)
        with open(os.path.join(session._spool_dir(), str(chunk_index)), 'wb') as chunk_file:
            chunk_file.write(data)

        request.env['chunk.upload.chunk'].sudo().create({
            'session_id': session.id,
            'chunk_index': chunk_index,
            'chunk_size': len(data),
        })
        session.write({
            'received_chunks': session.received_chunks + 1,
            'total_bytes': new_total,
        })

        return request.make_json_response({
            'received': session.received_chunks,
            'total': session.total_chunks,
        })

    @http.route('/chunk_upload/finalize', methods=['POST'], type='jsonrpc', auth='public')
    @add_guest_to_context
    def finalize_upload(self, session_token, thread_model=None, thread_id=None,
                        is_pending=False, **kwargs):
        """Assemble all chunks and create an ir.attachment.

        The client-supplied ``thread_model``/``thread_id``/``is_pending`` are
        accepted for backward compatibility but IGNORED — the attachment is
        built from the values stored on the session at init time, and access is
        re-verified. Returns {store_data, attachment_id} or {error}.
        """
        if not session_token:
            return {'error': 'session_token is required'}

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
            ('state', '=', 'in_progress'),
        ], limit=1)
        if not session:
            return {'error': 'Invalid or expired session token'}

        # Defence in depth: re-authorise against the stored target.
        self._require_post_access(session.thread_model, session.thread_id, **kwargs)

        chunks = session.chunk_ids  # already ordered by chunk_index via _order
        if len(chunks) != session.total_chunks:
            return {
                'error': (
                    f'Not all chunks received: got {len(chunks)}, '
                    f'expected {session.total_chunks}'
                )
            }

        spool_dir = session._spool_dir()
        chunk_data = []
        for chunk in chunks:
            with open(os.path.join(spool_dir, str(chunk.chunk_index)), 'rb') as chunk_file:
                chunk_data.append(chunk_file.read())
        raw_data = b''.join(chunk_data)

        # Build linkage from the SESSION (authorised at init), never from the
        # client. Mirrors /mail/attachment/upload.
        vals = {
            'name': session.filename,
            'raw': raw_data,
            'res_id': session.thread_id,
            'res_model': session.thread_model,
        }
        if session.is_pending:
            vals.update({'res_id': 0, 'res_model': 'mail.compose.message'})

        # Do not forward the (ignored) thread params to _post_add_create.
        post_kwargs = {k: v for k, v in kwargs.items()
                       if k not in ('thread_model', 'thread_id', 'is_pending')}
        try:
            attachment = request.env['ir.attachment'].sudo().create(vals)
            attachment._post_add_create(**post_kwargs)
        except AccessError:
            return {'error': _("You are not allowed to upload an attachment here.")}
        except Exception:
            _logger.exception('Failed to create attachment from chunked upload (session %s)', session_token)
            session.write({'state': 'failed'})
            session._cleanup_spool()
            return {'error': 'Failed to assemble attachment. See server logs for details.'}

        # Mark session complete and delete chunk data
        session.write({'state': 'complete'})
        session._cleanup_spool()
        session.chunk_ids.unlink()

        store = Store().add(
            attachment,
            lambda res: (
                res.from_method("_store_attachment_fields", chatter_fields=not request.env.user.share),
                res.from_method("_store_ownership_fields"),
            ),
        )
        return {'store_data': store, 'attachment_id': attachment.id}

    @http.route('/chunk_upload/abort', methods=['POST'], type='jsonrpc', auth='public')
    @add_guest_to_context
    def abort_upload(self, session_token, **kwargs):
        """Cancel a chunked upload session and clean up stored chunks."""
        if not session_token:
            return {'error': 'session_token is required'}

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
        ], limit=1)
        if session:
            session._cleanup_spool()
            session.chunk_ids.unlink()
            session.unlink()
        return {'status': 'aborted'}
