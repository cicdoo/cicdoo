{
    'name': "Barameg Chunk Upload",
    'summary': "Chunked file upload support for all upload endpoints",
    'description': """
Provides chunked file upload endpoints that allow large files to be uploaded
in smaller pieces, then assembled into a single ir.attachment on the server.

Endpoints:
  POST /chunk_upload/init      - Initialize a new upload session
  POST /chunk_upload/upload    - Upload a single chunk (multipart)
  POST /chunk_upload/finalize  - Assemble chunks and create the attachment
  POST /chunk_upload/abort     - Cancel a session and clean up

Patched upload paths:
  /mail/attachment/upload      - mail FileUploader (chunk_upload_patch.js)
  /base_import/set_file        - CSV/XLS import dialog (import_chunk_upload.js)
  /web/binary/upload_attachment - attach_document widget, bank statement import,
                                  vendor bills upload, and all other form-based
                                  binary uploads (binary_upload_patch.js)
    """,
    'author': "Barameg",
    'license': 'LGPL-3',
    'category': 'Technical',
    'version': '15.0.1.0.0',
    'depends': ['base', 'mail', 'web', 'base_import'],
    'data': [
        'security/ir.model.access.csv',
        'data/system_parameters.xml',
        'data/cron.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'chunk_upload/static/src/chunk_upload_patch.js',
            'chunk_upload/static/src/chunk_upload_progress.xml',
            'chunk_upload/static/src/chunk_upload_progress.scss',
            'chunk_upload/static/src/import_chunk_upload.js',
            'chunk_upload/static/src/binary_upload_patch.js',
        ],
    },
}
