odoo.define('chunk_upload.import_patch', function (require) {
    'use strict';

    var session = require('web.session');
    var importModule = require('base_import.import');

    var DataImport = importModule.DataImport;

    // ---------------------------------------------------------------------------
    // Helpers (same protocol as chunk_upload_patch.js)
    // ---------------------------------------------------------------------------

    function getChunkSize() {
        var mb = session.chunk_upload_chunk_size_mb;
        return (mb && mb > 0 ? mb : 30) * 1024 * 1024;
    }

    var _rpcId = 0;
    function jsonRpc(url, params) {
        _rpcId += 1;
        var id = _rpcId;
        return new Promise(function (resolve, reject) {
            var xhr = new XMLHttpRequest();
            xhr.open('POST', url);
            xhr.setRequestHeader('Content-Type', 'application/json');
            xhr.onload = function () {
                if (xhr.status < 200 || xhr.status >= 300) {
                    reject(new Error('Server error (HTTP ' + xhr.status + ')'));
                    return;
                }
                try {
                    var response = JSON.parse(xhr.responseText);
                    if (response.error) {
                        reject(new Error(
                            (response.error.data && response.error.data.message) ||
                            response.error.message
                        ));
                    } else {
                        resolve(response.result);
                    }
                } catch (e) {
                    reject(new Error('Invalid JSON response from server'));
                }
            };
            xhr.onerror = function () { reject(new Error('Network error')); };
            xhr.send(JSON.stringify({ jsonrpc: '2.0', method: 'call', id: id, params: params }));
        });
    }

    // ---------------------------------------------------------------------------
    // Patch DataImport.onfile_loaded to intercept files above the chunk threshold
    // ---------------------------------------------------------------------------

    DataImport.include({

        /**
         * Override onfile_loaded to intercept large files and upload them in
         * chunks.  Small files fall through to the original implementation.
         */
        onfile_loaded: function (event, from, to, arg) {
            var fileInput = this.$('input.oe_import_file')[0];
            var file = fileInput && fileInput.files && fileInput.files[0];

            if (!file || file.size <= getChunkSize()) {
                return this._super.apply(this, arguments);
            }

            // Mirror the UI setup from the original handler before the async work.
            if (arg != null) {
                this.toggle_partial(null);
            }
            this.$buttons.filter('.o_import_import, .o_import_validate').addClass('d-none');
            if (!this.$('input.oe_import_file').val()) {
                return this['settings_changed']();
            }

            this._chunkedImportUpload(file);
        },

        /**
         * Upload a large import file in chunks, then call finalize_import and
         * trigger settings_changed (which calls parse_preview) on success.
         *
         * @param {File} file
         */
        _chunkedImportUpload: function (file) {
            var self = this;
            var chunkSize = getChunkSize();
            var totalChunks = Math.ceil(file.size / chunkSize);

            (async function () {
                try {
                    var initResult = await jsonRpc('/chunk_upload/init', {
                        filename: file.name,
                        total_chunks: totalChunks,
                    });
                    if (initResult.error) {
                        throw new Error(initResult.error);
                    }
                    var sessionToken = initResult.session_token;

                    for (var i = 0; i < totalChunks; i++) {
                        var start = i * chunkSize;
                        var chunk = file.slice(start, start + chunkSize);

                        await new Promise(function (resolve, reject) {
                            var xhr = new XMLHttpRequest();
                            xhr.open('POST', '/chunk_upload/upload');
                            xhr.onload = function () {
                                if (xhr.status >= 200 && xhr.status < 300) {
                                    var resp = JSON.parse(xhr.responseText);
                                    if (resp.error) {
                                        reject(new Error(resp.error));
                                    } else {
                                        resolve(resp);
                                    }
                                } else {
                                    reject(new Error(
                                        'Chunk ' + i + ' upload failed (HTTP ' + xhr.status + ')'
                                    ));
                                }
                            };
                            xhr.onerror = function () {
                                reject(new Error('Network error during chunk upload'));
                            };
                            var form = new FormData();
                            form.append('csrf_token', odoo.csrf_token);
                            form.append('session_token', sessionToken);
                            form.append('chunk_index', String(i));
                            form.append('ufile', chunk, file.name);
                            xhr.send(form);
                        });
                    }

                    var finalizeResult = await jsonRpc('/chunk_upload/finalize_import', {
                        session_token: sessionToken,
                        import_id: self.id,
                    });
                    if (finalizeResult && finalizeResult.error) {
                        throw new Error(finalizeResult.error);
                    }

                    // Trigger the same callback the normal jsonp upload would fire.
                    self['settings_changed']();
                } catch (e) {
                    self.displayNotification({
                        type: 'danger',
                        message: e.message || 'Chunked upload failed',
                    });
                }
            })();
        },
    });
});
