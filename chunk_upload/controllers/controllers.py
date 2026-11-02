import logging
import mimetypes
import os

from odoo import http
from odoo.exceptions import AccessError
from odoo.http import request
from odoo.addons.mail.tools.discuss import Store

_logger = logging.getLogger(__name__)


IMPORT_EXTENSIONS = ('.csv', '.tsv', '.xls', '.xlsx', '.ods')
POST_ADD_CREATE_KWARGS = ('activity_id', 'voice')
MB = 1024 * 1024


def _limit(name, default):
    """Read a positive integer limit from ir.config_parameter."""
    value = request.env['ir.config_parameter'].sudo().get_param(f'chunk_upload.{name}')
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _get_session(token):
    """Return the caller's own in-progress session (empty recordset otherwise)."""
    Session = request.env['chunk.upload.session']
    if not token or not isinstance(token, str):
        return Session
    return Session.search([
        ('session_token', '=', token),
        ('state', '=', 'in_progress'),
        ('user_id', '=', request.env.uid),
    ], limit=1)


def _session_size(session):
    request.env.cr.execute(
        'SELECT COALESCE(SUM(octet_length(data)), 0) FROM chunk_upload_chunk WHERE session_id = %s',
        [session.id],
    )
    return request.env.cr.fetchone()[0]


def _missing_chunks(session):
    if len(session.chunk_ids) != session.total_chunks:
        return {
            'error': (
                f'Not all chunks received: got {len(session.chunk_ids)}, '
                f'expected {session.total_chunks}'
            )
        }
    return None


def _assemble(session):
    """Join the chunks, enforcing the total size cap before building the bytes."""
    if _session_size(session) > _limit('max_total_mb', 2048) * MB:
        return None
    return b''.join(chunk.data or b'' for chunk in session.chunk_ids)


class ChunkUploadController(http.Controller):

    @http.route('/chunk_upload/init', methods=['POST'], type='json', auth='user')
    def init_session(self, filename, total_chunks, **kwargs):
        """Initialize a chunked upload session.

        Returns:
            {session_token: str}
        """
        if not filename or not total_chunks or not isinstance(filename, str):
            return {'error': 'filename and total_chunks are required'}
        try:
            total_chunks = int(total_chunks)
        except (TypeError, ValueError):
            return {'error': 'total_chunks must be an integer'}
        if total_chunks < 1:
            return {'error': 'total_chunks must be >= 1'}
        if total_chunks > _limit('max_chunks', 1000):
            return {'error': 'total_chunks exceeds the allowed maximum'}

        filename = os.path.basename(filename.replace('\\', '/'))[:255]
        if not filename:
            return {'error': 'invalid filename'}

        Session = request.env['chunk.upload.session']
        open_sessions = Session.search_count([
            ('user_id', '=', request.env.uid),
            ('state', '=', 'in_progress'),
        ])
        if open_sessions >= _limit('max_sessions_per_user', 5):
            return {'error': 'Too many open upload sessions. Finish or abort one first.'}

        session = Session.create({
            'filename': filename,
            'total_chunks': total_chunks,
            'user_id': request.env.uid,
        })
        return {'session_token': session.session_token}

    @http.route('/chunk_upload/upload', methods=['POST'], type='http', auth='user')
    def upload_chunk(self, session_token, chunk_index, ufile, **kwargs):
        """Upload a single chunk of a file (multipart/form-data).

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

        session = _get_session(session_token)
        if not session:
            return request.make_json_response({'error': 'Invalid or expired session token'}, status=404)

        if not 0 <= chunk_index < session.total_chunks:
            return request.make_json_response({'error': 'chunk_index out of range'}, status=400)

        existing = request.env['chunk.upload.chunk'].search_count([
            ('session_id', '=', session.id),
            ('chunk_index', '=', chunk_index),
        ])
        if existing:
            return request.make_json_response({'error': f'Chunk {chunk_index} already received'}, status=409)

        max_chunk = _limit('max_chunk_mb', 128) * MB
        data = ufile.read(max_chunk + 1)
        if len(data) > max_chunk:
            return request.make_json_response({'error': 'Chunk too large'}, status=413)
        if _session_size(session) + len(data) > _limit('max_total_mb', 2048) * MB:
            return request.make_json_response({'error': 'Upload exceeds the maximum total size'}, status=413)

        try:
            with request.env.cr.savepoint():
                request.env['chunk.upload.chunk'].create({
                    'session_id': session.id,
                    'chunk_index': chunk_index,
                    'data': data,
                })
        except Exception:
            # unique(session_id, chunk_index) lost a race with a concurrent request
            return request.make_json_response({'error': f'Chunk {chunk_index} already received'}, status=409)
        session.invalidate_recordset(['received_chunks'])

        return request.make_json_response({
            'received': session.received_chunks,
            'total': session.total_chunks,
        })

    @http.route('/chunk_upload/finalize', methods=['POST'], type='json', auth='user')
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
        """
        session = _get_session(session_token)
        if not session:
            return {'error': 'Invalid or expired session token'}

        missing = _missing_chunks(session)
        if missing:
            return missing

        vals = {'name': session.filename}
        pending = bool(is_pending) and is_pending != 'false'
        if pending:
            vals.update({'res_id': 0, 'res_model': 'mail.compose.message'})
        elif (thread_model and thread_id) or (res_model and res_id):
            is_thread = bool(thread_model and thread_id)
            model_name, rec_id = (thread_model, thread_id) if is_thread else (res_model, res_id)
            try:
                rec_id = int(rec_id)
                Model = request.env[model_name]
            except (KeyError, TypeError, ValueError):
                return {'error': 'Invalid target record'}
            if is_thread and not Model._fields.get('message_ids'):
                return {'error': 'Invalid target record'}
            target = Model.browse(rec_id)
            if not target.exists():
                return {'error': 'Invalid target record'}
            try:
                target.check_access('write')
            except AccessError:
                return {'error': 'You are not allowed to upload an attachment here.'}
            vals.update({'res_model': model_name, 'res_id': rec_id})

        raw_data = _assemble(session)
        if raw_data is None:
            return {'error': 'Upload exceeds the maximum total size'}
        vals['raw'] = raw_data

        try:
            attachment = request.env['ir.attachment'].create(vals)
            attachment._post_add_create(**{k: v for k, v in kwargs.items() if k in POST_ADD_CREATE_KWARGS})
        except AccessError:
            return {'error': 'You are not allowed to upload an attachment here.'}
        except Exception:
            _logger.exception('Failed to create attachment from chunked upload (session %s)', session.id)
            session.write({'state': 'failed'})
            return {'error': 'Failed to assemble attachment. See server logs for details.'}

        session.write({'state': 'complete'})
        session.chunk_ids.unlink()

        # The access token is only needed for pending (composer) attachments.
        extra_fields = ['access_token'] if pending else []
        data = Store(attachment, extra_fields=extra_fields).get_result()

        return {
            'data': data,
            'store_data': data,
            'attachment_id': attachment.id,
        }

    @http.route('/chunk_upload/finalize_import', methods=['POST'], type='json', auth='user')
    def finalize_import(self, session_token, import_id, **kwargs):
        """Assemble all chunks and write the file to a base_import.import record.

        Returns:
            {result: true}   on success   (same shape as /base_import/set_file)
            {error: str}     on failure
        """
        if not import_id:
            return {'error': 'import_id is required'}

        session = _get_session(session_token)
        if not session:
            return {'error': 'Invalid or expired session token'}

        if not session.filename.lower().endswith(IMPORT_EXTENSIONS):
            return {'error': 'Unsupported file type for import'}

        try:
            import_record = request.env['base_import.import'].browse(int(import_id)).exists()
        except (TypeError, ValueError):
            import_record = None
        if not import_record or import_record.create_uid.id != request.env.uid:
            return {'error': 'Invalid import record'}

        missing = _missing_chunks(session)
        if missing:
            return missing

        raw_data = _assemble(session)
        if raw_data is None:
            return {'error': 'Upload exceeds the maximum total size'}

        file_type = (
            mimetypes.guess_type(session.filename)[0]
            or 'application/octet-stream'
        )

        try:
            import_record.write({
                'file': raw_data,
                'file_name': session.filename,
                'file_type': file_type,
            })
        except Exception:
            _logger.exception(
                'Failed to write assembled file to base_import.import %s (session %s)',
                import_id,
                session.id,
            )
            session.write({'state': 'failed'})
            return {'error': 'Failed to assemble import file. See server logs for details.'}

        session.write({'state': 'complete'})
        session.chunk_ids.unlink()

        return {'result': True}

    @http.route('/chunk_upload/abort', methods=['POST'], type='json', auth='user')
    def abort_upload(self, session_token, **kwargs):
        """Cancel one of the caller's chunked upload sessions and clean up chunks."""
        if not session_token or not isinstance(session_token, str):
            return {'error': 'session_token is required'}

        session = request.env['chunk.upload.session'].search([
            ('session_token', '=', session_token),
            ('user_id', '=', request.env.uid),
        ], limit=1)
        if session:
            session.chunk_ids.unlink()
            session.unlink()
        return {'status': 'aborted'}
