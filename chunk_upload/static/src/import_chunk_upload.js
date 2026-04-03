import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { rpc } from "@web/core/network/rpc";
import { session } from "@web/session";
import { FileInput } from "@web/core/file_input/file_input";
import { ImportAction } from "@base_import/import_action/import_action";
import { BaseImportModel } from "@base_import/import_model";

/**
 * The route used by FileInput and ImportAction's dropzone to upload the import
 * file.  We intercept calls to this route for files that exceed getChunkSize()
 * and route them through the chunked upload endpoints instead.
 */
const IMPORT_ROUTE = "/base_import/set_file";

function getChunkSize() {
    const mb = session.chunk_upload_chunk_size_mb;
    return (mb && mb > 0 ? mb : 30) * 1024 * 1024;
}

/**
 * Upload `file` in chunks and finalize by writing the assembled bytes directly
 * into the base_import.import record identified by `importId`.
 *
 * @param {File}     file       - the File object selected by the user
 * @param {number}   importId   - id of the base_import.import transient record
 * @param {Function} [onProgress] - optional callback(percent: number)
 * @returns {Promise<{result: true}>}
 */
async function chunkedImportUpload(file, importId, onProgress) {
    const chunkSize = getChunkSize();
    const totalChunks = Math.ceil(file.size / chunkSize);

    // 1. Initialise session
    const initResult = await rpc("/chunk_upload/init", {
        filename: file.name,
        total_chunks: totalChunks,
    });
    if (initResult.error) {
        throw new Error(initResult.error);
    }
    const { session_token } = initResult;

    try {
        // 2. Upload chunks sequentially, reporting progress after each one
        for (let i = 0; i < totalChunks; i++) {
            const start = i * chunkSize;
            const chunk = file.slice(start, start + chunkSize);

            const form = new FormData();
            form.append("csrf_token", odoo.csrf_token);
            form.append("session_token", session_token);
            form.append("chunk_index", String(i));
            form.append("ufile", chunk, file.name);

            const bytesBeforeChunk = i * chunkSize;
            const result = await new Promise((resolve, reject) => {
                const xhr = new XMLHttpRequest();
                xhr.open("POST", "/chunk_upload/upload");
                xhr.upload.onprogress = (ev) => {
                    if (!ev.lengthComputable || !onProgress) return;
                    const uploaded = bytesBeforeChunk + ev.loaded;
                    onProgress(Math.min(99, Math.round((uploaded / file.size) * 100)));
                };
                xhr.onload = () => {
                    if (xhr.status >= 200 && xhr.status < 300) {
                        resolve(JSON.parse(xhr.responseText));
                    } else {
                        reject(new Error(
                            _t("Chunk %(index)s upload failed (HTTP %(status)s)", {
                                index: i,
                                status: xhr.status,
                            })
                        ));
                    }
                };
                xhr.onerror = () => reject(new Error(_t("Network error during chunk upload")));
                xhr.send(form);
            });

            if (result.error) {
                throw new Error(result.error);
            }
            if (onProgress) {
                onProgress(Math.round(((i + 1) / totalChunks) * 100));
            }
        }

        // 3. Assemble and write directly into the base_import.import record
        const finalizeResult = await rpc("/chunk_upload/finalize_import", {
            session_token,
            import_id: importId,
        });
        if (finalizeResult.error) {
            throw new Error(finalizeResult.error);
        }

        return finalizeResult; // {result: true}
    } catch (e) {
        // Clean up the partial session so stale chunks don't linger
        await rpc("/chunk_upload/abort", { session_token }).catch(() => {});
        throw e;
    }
}

// ---------------------------------------------------------------------------
// 1. Patch FileInput.onFileInputChange
//
//    FileInput is the "Upload Data File" / "Load Data File" button rendered in
//    the import template.  When the selected file exceeds the chunk threshold
//    and the target route is the import set_file endpoint, we bypass the normal
//    single-request upload and use chunkedImportUpload instead.
// ---------------------------------------------------------------------------
patch(FileInput.prototype, {
    async onFileInputChange() {
        const files = [...(this.fileInputRef.el?.files || [])];
        if (
            this.props.route === IMPORT_ROUTE &&
            files.length === 1 &&
            files[0].size > getChunkSize()
        ) {
            this.state.isDisable = true;
            try {
                const result = await chunkedImportUpload(files[0], this.props.resId);
                // onUpload mirrors what the normal flow delivers: (parsedData, FileList)
                this.props.onUpload(result, this.fileInputRef.el?.files || []);
                if (this.fileInputRef.el) {
                    this.fileInputRef.el.value = null;
                }
            } catch (e) {
                // Surface the error through the notification service when available
                try {
                    this.env.services.notification.add(
                        e.message || _t("Chunked import upload failed"),
                        { type: "danger" }
                    );
                } catch (_) {
                    // env.services.notification not available — silently ignore
                }
            } finally {
                this.state.isDisable = false;
            }
            return;
        }
        return super.onFileInputChange();
    },
});

// ---------------------------------------------------------------------------
// 2. Patch ImportAction.setup
//
//    The dropzone in ImportAction.setup() calls this.uploadFiles() directly.
//    We wrap this.uploadFiles after the original setup() runs so that large
//    files dropped onto the dropzone are also handled via chunkedImportUpload.
//    The wrapper is transparent for all other routes / small files.
// ---------------------------------------------------------------------------
patch(ImportAction.prototype, {
    setup() {
        super.setup();

        const originalUploadFiles = this.uploadFiles;

        this.uploadFiles = async (route, params) => {
            if (route === IMPORT_ROUTE) {
                const files = params.ufile || [];
                const file = files[0];
                if (file && file.size > getChunkSize()) {
                    this.model.block(_t("Uploading file…"));
                    try {
                        return await chunkedImportUpload(file, params.id);
                    } catch (e) {
                        this.notification.add(
                            e.message || _t("Chunked import upload failed"),
                            { type: "danger" }
                        );
                        // Rethrow so the dropzone handler stops before calling
                        // handleFilesUpload on a record with no file data.
                        throw e;
                    } finally {
                        this.model.unblock();
                    }
                }
            }
            return originalUploadFiles(route, params);
        };
    },
});

// ---------------------------------------------------------------------------
// 3. Patch BaseImportModel.updateData — skip_fields caching (optimisation 4)
//
//    On the first load (fileChanged=true) parse_preview returns the full fields
//    tree; we cache it on the instance.  On subsequent calls (option changes)
//    we pass skip_fields=true so the server omits the tree from the response
//    (~90 % of payload), then restore the cached tree before _onLoadSuccess
//    runs (which would crash if res.fields is absent).
//
//    strftimeToHumanFormat is private in import_model.js so we replicate the
//    small inverse mapping here rather than importing from an unexported symbol.
// ---------------------------------------------------------------------------

/** Replicate the strftime → human-readable format conversion from import_model.js. */
const _PY_TO_HUMAN = {
    w: "d",  d: "DD",  a: "ddd",  A: "dddd",  j: "DDDD",
    U: "ww", W: "WW",  M: "mm",   m: "MM",    b: "MMM",
    B: "MMMM", Y: "YYYY", y: "YY", S: "ss",  h: "hh",
    H: "HH", p: "A",
};
function _strftimeToHuman(fmt) {
    if (!fmt) return fmt;
    return fmt.replace(/%([a-zA-Z])/g, (match, c) => _PY_TO_HUMAN[c] || match);
}

patch(BaseImportModel.prototype, {
    /**
     * Override updateData to:
     *  - pass skip_fields=true when a cached tree exists (option-change path)
     *  - restore the cached tree into res before _onLoadSuccess consumes it
     *  - cache the tree after a fresh file load
     */
    async updateData(fileChanged = false) {
        if (fileChanged) {
            this.importOptionsValues.sheet.value = "";
        }
        this.importMessages = [];

        const hasCached = Boolean(this._cachedFieldsTree);
        const skipFields = !fileChanged && hasCached;

        // Pass skip_fields via context, NOT as a positional arg.
        // Odoo's call_kw strips 'context' from kwargs and merges it into the
        // environment before dispatching — so subclasses that override
        // parse_preview with a fixed signature (no **kwargs) are never broken.
        const res = await this.orm.call(
            "base_import.import",
            "parse_preview",
            [this.id, this.formattedImportOptions, 10],
            skipFields ? { context: { skip_fields: true } } : {},
        );

        if (!res.error) {
            if (skipFields && hasCached) {
                // Server omitted fields; put the cached tree back so
                // _onLoadSuccess can read res.fields without crashing.
                res.fields = this._cachedFieldsTree;
            } else if (res.fields) {
                // Fresh load or first call: store for future re-parses.
                this._cachedFieldsTree = res.fields;
            }

            res.options.date_format = _strftimeToHuman(res.options.date_format);
            res.options.datetime_format = _strftimeToHuman(res.options.datetime_format);
            this._onLoadSuccess(res);
        } else {
            this._onLoadError();
        }
        return { res, error: res.error };
    },
});
