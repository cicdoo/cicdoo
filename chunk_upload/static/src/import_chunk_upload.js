/**
 * Chunked upload + skip_fields optimisation for the v16 legacy import UI.
 *
 * The v16 import action is `DataImport` — a legacy Backbone-style widget
 * defined via `odoo.define('base_import.import', ...)`. We patch it after
 * the module loads by overriding prototype methods.
 *
 * Two patches are applied:
 *
 * Patch A — file selection (onloaded_file / loaded_file state):
 *   If the selected file is larger than the chunk threshold, abort the
 *   jsonp-based set_file call and use chunked upload to
 *   /chunk_upload/finalize_import instead.
 *
 * Patch B — parse_preview (onpreviewing state):
 *   After the first successful preview, pass { skip_fields: true } in the
 *   RPC context on subsequent calls so the server reuses the cached field
 *   tree (the ~90 % smaller response).
 */

odoo.define("chunk_upload.import_patch", function (require) {
    "use strict";

    const baseImport = require("base_import.import");
    const session = require("web.session");
    const core = require("web.core");
    const _t = core._t;

    const DataImport = baseImport.DataImport;
    if (!DataImport) {
        return;
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------

    function getChunkSize() {
        const mb = session.chunk_upload_chunk_size_mb;
        return (mb && mb > 0 ? mb : 30) * 1024 * 1024;
    }

    /**
     * Upload a File in chunks to the chunk_upload endpoints, then call
     * /chunk_upload/finalize_import to link the assembled temp file to
     * a base_import.import record.
     *
     * @param {File}   file
     * @param {number} importId
     * @param {function(number)} [onProgress]
     * @returns {Promise<{status, file_name}>}
     */
    async function chunkedImportUpload(file, importId, onProgress) {
        const chunkSize = getChunkSize();
        const totalChunks = Math.ceil(file.size / chunkSize);

        const initResult = await _jsonRpc("/chunk_upload/init", {
            filename: file.name,
            total_chunks: totalChunks,
        });
        if (initResult.error) throw new Error(initResult.error);
        const { session_token } = initResult;

        try {
            for (let i = 0; i < totalChunks; i++) {
                const start = i * chunkSize;
                const form = new FormData();
                form.append("csrf_token", odoo.csrf_token);
                form.append("session_token", session_token);
                form.append("chunk_index", String(i));
                form.append("ufile", file.slice(start, start + chunkSize), file.name);

                const result = await new Promise((resolve, reject) => {
                    const xhr = new XMLHttpRequest();
                    xhr.open("POST", "/chunk_upload/upload");
                    xhr.upload.onprogress = (ev) => {
                        if (!ev.lengthComputable || !onProgress) return;
                        const uploaded = i * chunkSize + ev.loaded;
                        onProgress(Math.min(99, Math.round((uploaded / file.size) * 100)));
                    };
                    xhr.onload = () =>
                        xhr.status < 300
                            ? resolve(JSON.parse(xhr.responseText))
                            : reject(new Error(_t("Chunk %s upload failed (HTTP %s)", i, xhr.status)));
                    xhr.onerror = () => reject(new Error(_t("Network error during chunk upload")));
                    xhr.send(form);
                });

                if (result.error) throw new Error(result.error);
                if (onProgress) onProgress(Math.round(((i + 1) / totalChunks) * 100));
            }

            const finalizeResult = await _jsonRpc("/chunk_upload/finalize_import", {
                session_token,
                import_id: importId,
            });
            if (finalizeResult.error) throw new Error(finalizeResult.error);
            return finalizeResult;

        } catch (e) {
            await _jsonRpc("/chunk_upload/abort", { session_token }).catch(() => {});
            throw e;
        }
    }

    /**
     * Minimal JSON-RPC 2.0 helper for use outside OWL components.
     */
    function _jsonRpc(route, params) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.open("POST", route);
            xhr.setRequestHeader("Content-Type", "application/json");
            xhr.onload = () => {
                if (xhr.status >= 200 && xhr.status < 300) {
                    const response = JSON.parse(xhr.responseText);
                    resolve(response.result !== undefined ? response.result : response);
                } else {
                    reject(new Error(`HTTP ${xhr.status}`));
                }
            };
            xhr.onerror = () => reject(new Error("Network error"));
            xhr.send(
                JSON.stringify({
                    jsonrpc: "2.0",
                    method: "call",
                    id: Math.floor(Math.random() * 1e9),
                    params: params || {},
                })
            );
        });
    }

    // ------------------------------------------------------------------
    // Patch A — file selection (onloaded_file)
    //   Original calls jsonp → /base_import/set_file.
    //   For large files we use chunked upload instead.
    // ------------------------------------------------------------------
    const _originalOnLoadedFile = DataImport.prototype.onfile_loaded;
    DataImport.prototype.onfile_loaded = function () {
        const fileInput = this.$("input.oe_import_file")[0];
        const file = fileInput && fileInput.files && fileInput.files[0];

        if (!file || file.size <= getChunkSize()) {
            return _originalOnLoadedFile.apply(this, arguments);
        }

        const self = this;

        // Mirror the UI updates the original does before the jsonp call.
        const parts = file.name.split(".");
        const ext = parts.pop();
        this.$("#oe_imported_file").text(parts.join("."));
        this.$("#oe_imported_file_extension").text("." + ext);
        const $importBox = this.$form.find(".oe_import_box").removeClass("d-none o_hidden").show();
        this.$buttons.filter(".o_import_import, .o_import_validate").addClass("d-none");

        // Clear so re-selecting the same file triggers onchange again.
        fileInput.value = "";

        // Inject a progress bar at the top of the (now-visible) import settings box.
        const PROGRESS_ID = "o_chunk_import_progress";
        var staleBar = document.getElementById(PROGRESS_ID);
        if (staleBar) staleBar.remove();

        var progressEl = document.createElement("div");
        progressEl.id = PROGRESS_ID;
        progressEl.style.cssText = "margin-bottom:10px;padding:0 4px";
        progressEl.innerHTML = (
            '<div style="display:flex;justify-content:space-between;margin-bottom:4px">' +
            '  <small style="color:#6c757d;font-style:italic">' + _t("Uploading…") + ' ' + file.name + '</small>' +
            '  <small id="' + PROGRESS_ID + '_pct" style="font-weight:600;color:#0d6efd">0%</small>' +
            '</div>' +
            '<div style="height:5px;background:rgba(0,0,0,.1);border-radius:3px;overflow:hidden">' +
            '  <div id="' + PROGRESS_ID + '_bar"' +
            '       style="height:100%;width:0%;background:#0d6efd;border-radius:3px;transition:width 0.3s ease">' +
            '  </div>' +
            '</div>'
        );

        const importBoxEl = $importBox[0];
        if (importBoxEl) {
            importBoxEl.insertBefore(progressEl, importBoxEl.firstChild);
        } else {
            document.body.appendChild(progressEl);
        }

        function onImportProgress(pct) {
            var bar = document.getElementById(PROGRESS_ID + "_bar");
            var pctEl = document.getElementById(PROGRESS_ID + "_pct");
            if (bar) bar.style.width = pct + "%";
            if (pctEl) pctEl.textContent = pct + "%";
        }

        function removeProgress() {
            var el = document.getElementById(PROGRESS_ID);
            if (el) el.remove();
        }

        chunkedImportUpload(file, this.id, onImportProgress).then(() => {
            removeProgress();
            // Mimic the set_file callback: trigger the previewing state.
            self["settings_changed"]();
        }).catch((e) => {
            removeProgress();
            self.displayNotification({
                type: "danger",
                message: e.message || _t("Chunked import upload failed"),
            });
        });
    };

    // ------------------------------------------------------------------
    // Patch B — parse_preview (onpreviewing) — skip_fields optimisation
    //   Inject skip_fields: true into the RPC context on re-parse calls
    //   so the server reuses the cached field tree.
    // ------------------------------------------------------------------
    const _originalOnPreviewing = DataImport.prototype.onpreviewing;
    DataImport.prototype.onpreviewing = function () {
        const self = this;
        const originalRpc = this._rpc.bind(this);
        const firstPreview = !this._chunkUploadFieldsCached;

        this._rpc = function (params, options) {
            if (
                params &&
                params.model === "base_import.import" &&
                params.method === "parse_preview" &&
                !firstPreview
            ) {
                params = Object.assign({}, params, {
                    kwargs: Object.assign({}, params.kwargs, {
                        context: Object.assign(
                            {},
                            params.kwargs && params.kwargs.context,
                            { skip_fields: true }
                        ),
                    }),
                });
            }
            return originalRpc(params, options).then((result) => {
                if (params && params.method === "parse_preview" && !result.error) {
                    self._chunkUploadFieldsCached = true;
                }
                return result;
            });
        };

        const ret = _originalOnPreviewing.apply(this, arguments);
        Promise.resolve(ret).finally(() => {
            this._rpc = originalRpc;
        });
        return ret;
    };
});
