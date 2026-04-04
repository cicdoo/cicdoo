import logging
import os
import tempfile

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)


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

        existing = request.env['chunk.upload.chunk'].sudo().search([
            ('session_id', '=', session.id),
            ('chunk_index', '=', chunk_index),
        ], limit=1)
        if existing:
            return request.make_json_response({'error': f'Chunk {chunk_index} already received'}, status=409)

        data = ufile.read()
        request.env['chunk.upload.chunk'].sudo().create({
            'session_id': session.id,
            'chunk_index': chunk_index,
            'data': data,
        })
        session.sudo().write({'received_chunks': session.received_chunks + 1})

        return request.make_json_response({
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

        Response shape mirrors /mail/attachment/upload so the v16 mail JS
        _onAttachmentUploaded handler can consume it without modification.

        Returns:
            {id, name, filename, mimetype, size}  on success
            {error: str}                          on failure
        """
        if not session_token:
            return {'error': 'session_token is required'}

        session = request.env['chunk.upload.session'].sudo().search([
            ('session_token', '=', session_token),
            ('state', '=', 'in_progress'),
        ], limit=1)
        if not session:
            return {'error': 'Invalid or expired session token'}

        chunks = session.chunk_ids  # ordered by chunk_index via _order
        if len(chunks) != session.total_chunks:
            return {
                'error': (
                    f'Not all chunks received: got {len(chunks)}, '
                    f'expected {session.total_chunks}'
                )
            }

        # Stream chunks to a temp file to avoid a single large allocation.
        try:
            suffix = os.path.splitext(session.filename)[1] or '.tmp'
            tmp = tempfile.NamedTemporaryFile(
                suffix=suffix, prefix='chunk_upload_', delete=False
            )
            for chunk in chunks:
                tmp.write(chunk.data or b'')
            tmp.flush()
            tmp.close()
        except Exception:
            _logger.exception(
                'Failed to write temp file for upload (session %s)', session_token
            )
            session.sudo().write({'state': 'failed'})
            return {'error': 'Failed to assemble attachment. See server logs for details.'}

        try:
            with open(tmp.name, 'rb') as f:
                raw_data = f.read()
        finally:
            os.unlink(tmp.name)

        vals = {'name': session.filename, 'raw': raw_data}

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
            _logger.exception(
                'Failed to create attachment from chunked upload (session %s)', session_token
            )
            session.sudo().write({'state': 'failed'})
            return {'error': 'Failed to assemble attachment. See server logs for details.'}

        session.sudo().write({'state': 'complete'})
        session.chunk_ids.unlink()

        attachmentData = {
            'id': attachment.id,
            'name': attachment.name,
            'filename': attachment.name,
            'mimetype': attachment.mimetype,
            'size': attachment.file_size,
        }
        if attachment.access_token:
            attachmentData['accessToken'] = attachment.access_token
        return attachmentData

    @http.route('/chunk_upload/finalize_import', methods=['POST'], type='json', auth='user')
    def finalize_import(self, session_token, import_id, **kwargs):
        """Assemble all chunks into a temp file and link it to a base_import.import record.

        auth='user' because we browse base_import.import without sudo().

        Returns:
            {status: 'ready', file_name: str}  on success
            {error: str}                        on failure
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

        # Write assembled bytes to a temp file so the import can stream it
        # without loading everything into memory.
        try:
            suffix = os.path.splitext(session.filename)[1] or '.tmp'
            tmp = tempfile.NamedTemporaryFile(
                suffix=suffix, prefix='chunk_import_', delete=False
            )
            for chunk in chunks:
                tmp.write(chunk.data or b'')
            tmp.flush()
            tmp.close()
        except Exception:
            _logger.exception(
                'Failed to write temp file for import (session %s)', session_token
            )
            session.sudo().write({'state': 'failed'})
            return {'error': 'Failed to assemble import file. See server logs for details.'}

        # Link temp file to the base_import.import record (no sudo — auth='user').
        import_record = request.env['base_import.import'].browse(int(import_id))
        if not import_record.exists():
            os.unlink(tmp.name)
            return {'error': f'import record {import_id} not found'}

        import_record.write({
            'file_name': session.filename,
            'file_type': _guess_content_type(session.filename),
            'file_path': tmp.name,
            # Clear the binary field so the original reader cannot be triggered.
            'file': False,
        })

        session.sudo().write({'state': 'complete'})
        session.chunk_ids.unlink()

        return {'status': 'ready', 'file_name': session.filename}

    @http.route('/chunk_upload/abort', methods=['POST'], type='json', auth='public')
    def abort_upload(self, session_token=None, **kwargs):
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


def _guess_content_type(filename):
    """Return a basic MIME type from file extension."""
    ext = os.path.splitext(filename)[1].lower()
    return {
        '.csv': 'text/csv',
        '.xls': 'application/vnd.ms-excel',
        '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    }.get(ext, 'application/octet-stream')
