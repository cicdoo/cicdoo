import json
import logging
import mimetypes
import os
import tempfile

from odoo import http
from odoo.http import request
from werkzeug.wrappers import Response

_logger = logging.getLogger(__name__)


def _json_response(data, status=200):
    return Response(
        json.dumps(data, default=str),
        headers=[('Content-Type', 'application/json')],
        status=status,
    )


class ChunkUploadController(http.Controller):

    @http.route('/chunk_upload/init', methods=['POST'], type='json', auth='public')
    def init_session(self, filename, total_chunks, **kwargs):
        """Initialize a chunked upload session.

        Returns:
            {session_token: str}
        """
        if not filename or not total_chunks:
            return {'error': 'filename and total_chunks are required'}
        try:
            total_chunks = int(total_chunks)
        except (TypeError, ValueError):
            return {'error': 'total_chunks must be an integer'}
        if total_chunks < 1:
            return {'error': 'total_chunks must be >= 1'}

        session = request.env['chunk.upload.session'].sudo().create({
            'filename': filename,
            'total_chunks': total_chunks,
        })
        return {'session_token': session.session_token}

    @http.route('/chunk_upload/upload', methods=['POST'], type='http', auth='public')
    def upload_chunk(self, session_token, chunk_index, ufile, **kwargs):
        """Upload a single chunk of a file (multipart/form-data).

        Params:
            session_token  - token from /chunk_upload/init
            chunk_index    - 0-based index of this chunk
            ufile          - the chunk bytes as a file upload field

        Returns JSON:
            {received: int, total: int}  on success
            {error: str}                 on failure
        """
        if not session_token:
            return _json_response({'error': 'session_token is required'}, status=400)
        try:
            chunk_index = int(chunk_index)
        except (TypeError, ValueError):
            return _json_response({'error': 'chunk_index must be an integer'}, status=400)

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
            ('state', '=', 'in_progress'),
        ], limit=1)
        if not session:
            return _json_response({'error': 'Invalid or expired session token'}, status=404)

        # Prevent duplicate chunks
        existing = request.env['chunk.upload.chunk'].sudo().search([
            ('session_id', '=', session.id),
            ('chunk_index', '=', chunk_index),
        ], limit=1)
        if existing:
            return _json_response({'error': f'Chunk {chunk_index} already received'}, status=409)

        data = ufile.read()
        request.env['chunk.upload.chunk'].sudo().create({
            'session_id': session.id,
            'chunk_index': chunk_index,
            'data': data,
        })
        session.sudo().write({'received_chunks': session.received_chunks + 1})

        return _json_response({
            'received': session.received_chunks,
            'total': session.total_chunks,
        })

    @http.route('/chunk_upload/finalize', methods=['POST'], type='json', auth='public')
    def finalize_upload(
        self,
        session_token,
        res_model=False,
        res_id=False,
        thread_model=False,
        thread_id=False,
        is_pending=False,
        **kwargs,
    ):
        """Assemble all chunks and create an ir.attachment.

        Mirrors the parameters of /mail/attachment/upload and
        /web/binary/upload_attachment so clients can switch endpoints
        transparently after chunking is done.

        Returns:
            {attachment_id, filename, mimetype, size}  on success
            {error: str}                               on failure
        """
        if not session_token:
            return {'error': 'session_token is required'}

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
            ('state', '=', 'in_progress'),
        ], limit=1)
        if not session:
            return {'error': 'Invalid or expired session token'}

        chunks = session.chunk_ids  # already ordered by chunk_index via _order
        if len(chunks) != session.total_chunks:
            return {
                'error': (
                    f'Not all chunks received: got {len(chunks)}, '
                    f'expected {session.total_chunks}'
                )
            }

        # Assemble raw bytes from ordered chunks, streaming through a temp file
        # to avoid holding all chunk data and the joined result in memory at once.
        tmp_fd, tmp_path = tempfile.mkstemp()
        try:
            with os.fdopen(tmp_fd, 'wb') as tmp_file:
                for chunk in chunks:
                    tmp_file.write(chunk.data or b'')
                    chunk.invalidate_cache(['data'], chunk.ids)
            with open(tmp_path, 'rb') as tmp_file:
                raw_data = tmp_file.read()
        finally:
            os.unlink(tmp_path)

        vals = {'name': session.filename, 'raw': raw_data}

        # Determine attachment linkage (same logic as mail attachment upload)
        if is_pending and is_pending != 'false':
            vals.update({'res_id': 0, 'res_model': 'mail.compose.message'})
        elif thread_model and thread_id:
            vals.update({'res_model': thread_model, 'res_id': int(thread_id)})
        elif res_model and res_id:
            vals.update({'res_model': res_model, 'res_id': int(res_id)})

        try:
            attachment = request.env['ir.attachment'].sudo().create(vals)
            attachment._post_add_create()
        except Exception:
            _logger.exception('Failed to create attachment from chunked upload (session %s)', session_token)
            session.sudo().write({'state': 'failed'})
            return {'error': 'Failed to assemble attachment. See server logs for details.'}

        # Mark session complete and delete chunk data
        session.sudo().write({'state': 'complete'})
        session.chunk_ids.unlink()

        return {
            'id': attachment.id,
            'filename': attachment.name,
            'name': attachment.name,
            'mimetype': attachment.mimetype,
            'size': attachment.file_size,
        }

    @http.route('/chunk_upload/finalize_import', methods=['POST'], type='json', auth='user')
    def finalize_import(self, session_token, import_id, **kwargs):
        """Assemble all chunks and write bytes into a base_import.import record.

        Params:
            session_token - token from /chunk_upload/init
            import_id     - ID of the base_import.import transient record

        Returns:
            {result: True}  on success  (matches /base_import/set_file shape)
            {error: str}    on failure
        """
        if not session_token:
            return {'error': 'session_token is required'}
        if not import_id:
            return {'error': 'import_id is required'}

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
            ('state', '=', 'in_progress'),
        ], limit=1)
        if not session:
            return {'error': 'Invalid or expired session token'}

        chunks = session.chunk_ids
        if len(chunks) != session.total_chunks:
            return {
                'error': (
                    f'Not all chunks received: got {len(chunks)}, '
                    f'expected {session.total_chunks}'
                )
            }

        tmp_fd, tmp_path = tempfile.mkstemp()
        try:
            with os.fdopen(tmp_fd, 'wb') as tmp_file:
                for chunk in chunks:
                    tmp_file.write(chunk.data or b'')
                    chunk.invalidate_cache(['data'], chunk.ids)
            with open(tmp_path, 'rb') as tmp_file:
                raw_data = tmp_file.read()
        finally:
            os.unlink(tmp_path)
        file_type = mimetypes.guess_type(session.filename)[0] or 'application/octet-stream'

        try:
            import_record = request.env['base_import.import'].browse(int(import_id))
            import_record.write({
                'file': raw_data,
                'file_name': session.filename,
                'file_type': file_type,
            })
        except Exception:
            _logger.exception(
                'Failed to write chunked import data (session %s)', session_token
            )
            session.sudo().write({'state': 'failed'})
            return {'error': 'Failed to assemble import file. See server logs for details.'}

        session.sudo().write({'state': 'complete'})
        session.chunk_ids.unlink()

        return {'result': True}

    @http.route('/chunk_upload/abort', methods=['POST'], type='json', auth='public')
    def abort_upload(self, session_token, **kwargs):
        """Cancel a chunked upload session and clean up stored chunks.

        Returns:
            {status: 'aborted'}
        """
        if not session_token:
            return {'error': 'session_token is required'}

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
        ], limit=1)
        if session:
            session.chunk_ids.unlink()
            session.unlink()
        return {'status': 'aborted'}
