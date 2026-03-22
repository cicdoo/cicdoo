import logging

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)


def _json_error(message, status=400):
    return request.make_json_response({'error': message}, status=status)


def _get_active_session(session_token):
    return request.env['chunk.upload.session'].sudo().search([
        ('session_token', '=', session_token),
        ('state', '=', 'in_progress'),
    ], limit=1)


class ChunkUploadController(http.Controller):

    @http.route('/chunk_upload/init', methods=['POST'], type='json', auth='public')
    def init_session(self, filename, total_chunks=False, file_size=False, **kwargs):
        """Initialize a chunked upload session.

        Returns:
            {session_token: str}
        """
        if not filename or not total_chunks:
            return {'error': 'filename and total_chunks are required'}
        # Read configured chunk size to echo back to the client
        icp = request.env['ir.config_parameter'].sudo()
        try:
            chunk_size_mb = int(icp.get_param('chunk_upload.chunk_size_mb', default=90))
        except (ValueError, TypeError):
            chunk_size_mb = 90
        chunk_size_mb = max(chunk_size_mb, 1)

        if file_size:
            try:
                file_size = int(file_size)
            except (TypeError, ValueError):
                file_size = False
        if file_size and file_size > 0:
            chunk_bytes = chunk_size_mb * 1024 * 1024
            total_chunks = max(1, (file_size + chunk_bytes - 1) // chunk_bytes)
        else:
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
        # Return session token and the chunk size setting so the webclient can align
        return {
            'session_token': session.session_token,
            'chunk_size_mb': chunk_size_mb,
            'total_chunks': total_chunks,
        }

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
            return _json_error('session_token is required')
        try:
            chunk_index = int(chunk_index)
        except (TypeError, ValueError):
            return _json_error('chunk_index must be an integer')
        if chunk_index < 0:
            return _json_error('chunk_index must be >= 0')

        session = _get_active_session(session_token)
        if not session:
            return _json_error('Invalid or expired session token', status=404)

        if chunk_index >= session.total_chunks:
            return _json_error('chunk_index exceeds declared total_chunks')

        # Prevent duplicate chunks
        existing = request.env['chunk.upload.chunk'].sudo().search([
            ('session_id', '=', session.id),
            ('chunk_index', '=', chunk_index),
        ], limit=1)
        if existing:
            return _json_error(f'Chunk {chunk_index} already received', status=409)

        data = ufile.read()
        try:
            request.env['chunk.upload.chunk'].sudo().create({
                'session_id': session.id,
                'chunk_index': chunk_index,
                'data': data,
            })
            session.sudo().write({'received_chunks': session.received_chunks + 1})
        except Exception:
            _logger.exception('Failed to persist chunk %s for session %s', chunk_index, session_token)
            return _json_error('Failed to store chunk. See server logs for details.', status=500)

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

        Mirrors the parameters of /mail/attachment/upload and
        /web/binary/upload_attachment so clients can switch endpoints
        transparently after chunking is done.

        Returns:
            {attachment_id, filename, mimetype, size}  on success
            {error: str}                               on failure
        """
        if not session_token:
            return {'error': 'session_token is required'}

        session = _get_active_session(session_token)
        if not session:
            return {'error': 'Invalid or expired session token'}

        chunks = session.chunk_ids  # already ordered by chunk_index via _order
        if len(chunks) != session.total_chunks or session.received_chunks != session.total_chunks:
            return {
                'error': (
                    f'Not all chunks received: got {len(chunks)}, '
                    f'expected {session.total_chunks}'
                )
            }

        # Assemble raw bytes from ordered chunks
        raw_data = b''.join(chunk.data or b'' for chunk in chunks)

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
            attachment._post_add_create(**kwargs)
        except Exception:
            _logger.exception('Failed to create attachment from chunked upload (session %s)', session_token)
            session.sudo().write({'state': 'failed'})
            return {'error': 'Failed to assemble attachment. See server logs for details.'}

        # Mark session complete and delete chunk data
        session.sudo().write({
            'state': 'complete',
            'received_chunks': session.total_chunks,
        })
        session.chunk_ids.unlink()

        return {
            'attachment_id': attachment.id,
            'mimetype': attachment.mimetype,
            'name': attachment.name,
            'filename': attachment.name,
            'size': attachment.file_size,
        }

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
