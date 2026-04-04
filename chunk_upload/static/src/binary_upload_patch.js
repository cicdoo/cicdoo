odoo.define('chunk_upload.binary_upload_patch', function (require) {
    'use strict';

    var session = require('web.session');

    // ---------------------------------------------------------------------------
    // Helpers (same protocol as import_chunk_upload.js)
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
    // Intercept form.o_form_binary_form submits to /web/binary/upload_attachment
    // ---------------------------------------------------------------------------

    /**
     * Upload a large file in chunks, then assemble it as an ir.attachment.
     * Fires the same jQuery window event the original endpoint would have fired.
     *
     * @param {File}   file
     * @param {string} resModel   value of <input name="model">
     * @param {string} resId      value of <input name="id">
     * @param {string} callback   value of <input name="callback">  (= the fileupload_id)
     */
    function chunkedBinaryUpload(file, resModel, resId, callback) {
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

                var finalizeParams = { session_token: sessionToken };
                if (resModel) { finalizeParams.res_model = resModel; }
                if (resId)    { finalizeParams.res_id    = resId; }

                var finalizeResult = await jsonRpc('/chunk_upload/finalize', finalizeParams);
                if (finalizeResult && finalizeResult.error) {
                    throw new Error(finalizeResult.error);
                }

                // Fire the same window event that /web/binary/upload_attachment fires.
                // The original response shape is [{id, filename, mimetype, size}].
                var attachmentData = [{
                    id:       finalizeResult.id,
                    filename: finalizeResult.filename || finalizeResult.name,
                    mimetype: finalizeResult.mimetype,
                    size:     finalizeResult.size,
                }];
                if (callback) {
                    $(window).trigger(callback, attachmentData);
                }
            } catch (e) {
                // Notify the user and, if there is a callback listener, fire it
                // with an error payload so the caller can unblock the UI.
                console.error('[chunk_upload] binary upload error:', e);
                if (window.odoo && odoo.notification) {
                    odoo.notification.add(e.message || 'Chunked upload failed', { type: 'danger' });
                }
                if (callback) {
                    $(window).trigger(callback, [{ error: e.message || 'Chunked upload failed' }]);
                }
            }
        })();
    }

    // ---------------------------------------------------------------------------
    // Delegate: intercept submit on any o_form_binary_form targeting
    // /web/binary/upload_attachment before the browser sends it.
    // ---------------------------------------------------------------------------

    $(document).on('submit', 'form.o_form_binary_form', function (ev) {
        var $form   = $(this);
        var action  = ($form.attr('action') || '').split('?')[0].replace(/\/$/, '');

        if (action !== '/web/binary/upload_attachment') {
            return;  // not our concern
        }

        var fileInput = $form.find('input[type="file"]')[0];
        var file      = fileInput && fileInput.files && fileInput.files[0];

        if (!file || file.size <= getChunkSize()) {
            return;  // small file — let the native form submit proceed
        }

        // Large file: take over.
        ev.preventDefault();
        ev.stopImmediatePropagation();

        var resModel = ($form.find('input[name="model"]').val()    || '').trim();
        var resId    = ($form.find('input[name="id"]').val()       || '').trim();
        var callback = ($form.find('input[name="callback"]').val() || '').trim();

        chunkedBinaryUpload(file, resModel, resId, callback);
    });
});
