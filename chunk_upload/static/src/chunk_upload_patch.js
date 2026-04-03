/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { session } from "@web/session";
import { FileUploader } from "@web/views/fields/file_handler";
import { getDataURLFromFile } from "@web/core/utils/urls";
import { registerPatch } from "@mail/model/model_core";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function getChunkSize() {
    const mb = session.chunk_upload_chunk_size_mb;
    return (mb && mb > 0 ? mb : 30) * 1024 * 1024;
}

let _rpcId = 0;
function jsonRpc(url, params) {
    _rpcId += 1;
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", url);
        xhr.setRequestHeader("Content-Type", "application/json");
        xhr.onload = () => {
            if (xhr.status < 200 || xhr.status >= 300) {
                reject(new Error(`Server error (HTTP ${xhr.status})`));
                return;
            }
            try {
                const response = JSON.parse(xhr.responseText);
                if (response.error) {
                    reject(new Error(response.error.data?.message || response.error.message));
                } else {
                    resolve(response.result);
                }
            } catch (e) {
                reject(new Error(_t("Invalid JSON response from server")));
            }
        };
        xhr.onerror = () => reject(new Error(_t("Network error")));
        xhr.send(JSON.stringify({
            jsonrpc: "2.0",
            method: "call",
            params: params,
            id: _rpcId,
        }));
    });
}

// ---------------------------------------------------------------------------
// Per-attachment DOM progress bar
// Inserted above the attachment element identified by its localId.
// The attachment card renders: t-att-data-id="attachmentCard.attachment.localId"
// ---------------------------------------------------------------------------

function setProgress(localId, pct, filename) {
    const target = document.querySelector(
        `[data-id="${CSS.escape(localId)}"]`
    );
    if (!target) return;

    let anchor = target.closest(".o_AttachmentList_attachment");
    if (!anchor) anchor = target;
    const parent = anchor.parentNode;
    if (!parent) return;

    let bar = parent.querySelector(
        `.o-chunk-progress-bar[data-for="${CSS.escape(localId)}"]`
    );
    if (!bar) {
        bar = document.createElement("div");
        bar.className = "o-chunk-progress-bar";
        bar.dataset.for = localId;
        parent.insertBefore(bar, anchor);
    }

    bar.innerHTML = `
        <div class="o-chunk-bar-info">${filename} &mdash; ${pct}%</div>
        <div class="o-chunk-bar-track">
            <div class="o-chunk-bar-fill" style="width:${pct}%"></div>
        </div>
    `;
}

function removeBar(localId) {
    const old = document.querySelector(
        `.o-chunk-progress-bar[data-for="${CSS.escape(localId)}"]`
    );
    if (old) old.remove();
}

// Temporary ID counter for placeholder attachments.
let _tmpId = 0;

// ---------------------------------------------------------------------------
// 1. Patch web.FileUploader (binary / many2many_binary fields)
//    Bypass the frontend size gate; pass large files as raw File objects.
// ---------------------------------------------------------------------------
patch(FileUploader.prototype, "chunk_upload.FileUploader", {
    async onFileChange(ev) {
        const files = [...ev.target.files];
        if (!files.length) return;
        const { target } = ev;
        for (const file of files) {
            this.state.isUploading = true;
            try {
                if (file.size > getChunkSize()) {
                    await this.props.onUploaded({
                        name: file.name,
                        size: file.size,
                        type: file.type,
                        file,
                        objectUrl: file.type === "application/pdf"
                            ? URL.createObjectURL(file) : null,
                    });
                } else {
                    const data = await getDataURLFromFile(file);
                    if (!file.size) {
                        console.warn(`Error while uploading file : ${file.name}`);
                    }
                    await this.props.onUploaded({
                        name: file.name,
                        size: file.size,
                        type: file.type,
                        data: data.split(",")[1],
                        objectUrl: file.type === "application/pdf"
                            ? URL.createObjectURL(file) : null,
                    });
                }
            } finally {
                this.state.isUploading = false;
            }
        }
        target.value = null;
        if (this.props.multiUpload && this.props.onUploadComplete) {
            this.props.onUploadComplete({});
        }
    },
});

// ---------------------------------------------------------------------------
// 2. Patch the mail FileUploader model (_performUpload).
//
//    In v16, FileUploader is a mail model (registerModel), not an OWL
//    component, so we use registerPatch.
//
//    _performUpload signature: ({ files })
//    composer/thread are accessed via this.composerView.composer / this.thread
// ---------------------------------------------------------------------------
registerPatch({
    name: "FileUploader",
    recordMethods: {
        async _performUpload({ files }) {
            const chunkSize = getChunkSize();
            const fileArray = [...files];
            const smallFiles = fileArray.filter((f) => f.size <= chunkSize);
            const largeFiles = fileArray.filter((f) => f.size > chunkSize);

            // Small files — delegate entirely to the original implementation.
            if (smallFiles.length) {
                await this._super({ files: smallFiles });
            }

            // Large files — chunked upload with per-file progress bar.
            for (const file of largeFiles) {
                if (!this.exists()) return;

                const composer = this.composerView && this.composerView.composer;
                const thread = this.thread;

                // Insert a placeholder so the UI shows the attachment immediately.
                const uploadingAttachment = this.messaging.models["Attachment"].insert({
                    composer,
                    filename: file.name,
                    id: --_tmpId,
                    isUploading: true,
                    mimetype: file.type,
                    name: file.name,
                    originThread: !composer && thread ? thread : undefined,
                });

                await this._chunkedUploadFile({ composer, file, thread, uploadingAttachment });
            }

            // Clear the file input (same as original v16 _performUpload).
            if (this.fileInput) {
                this.fileInput.value = "";
            }
        },

        async _chunkedUploadFile({ composer, file, thread, uploadingAttachment }) {
            const chunkSize = getChunkSize();
            const totalChunks = Math.ceil(file.size / chunkSize);
            const tmpURL = URL.createObjectURL(file);
            const localId = uploadingAttachment.localId;

            try {
                // 1. Initialise the upload session.
                const initResult = await jsonRpc("/chunk_upload/init", {
                    filename: file.name,
                    total_chunks: totalChunks,
                });
                if (initResult.error) throw new Error(initResult.error);
                const { session_token } = initResult;

                setProgress(localId, 0, file.name);

                // 2. Upload each chunk with XHR so we get onprogress events.
                for (let i = 0; i < totalChunks; i++) {
                    const start = i * chunkSize;
                    const bytesBeforeChunk = i * chunkSize;

                    const result = await new Promise((resolve, reject) => {
                        const xhr = new XMLHttpRequest();
                        xhr.open("POST", "/chunk_upload/upload");

                        xhr.upload.onprogress = (ev) => {
                            if (!ev.lengthComputable) return;
                            const uploaded = bytesBeforeChunk + ev.loaded;
                            setProgress(
                                localId,
                                Math.min(99, Math.round((uploaded / file.size) * 100)),
                                file.name
                            );
                        };

                        xhr.onload = () => {
                            if (xhr.status < 200 || xhr.status >= 300) {
                                reject(new Error(
                                    _t("Chunk %(i)s upload failed (HTTP %(s)s)",
                                        { i, s: xhr.status })
                                ));
                            } else {
                                resolve(JSON.parse(xhr.responseText));
                            }
                        };

                        xhr.onerror = () =>
                            reject(new Error(_t("Network error during chunk upload")));

                        const form = new FormData();
                        form.append("csrf_token", odoo.csrf_token);
                        form.append("session_token", session_token);
                        form.append("chunk_index", String(i));
                        form.append("ufile", file.slice(start, start + chunkSize), file.name);
                        xhr.send(form);
                    });

                    if (result.error) throw new Error(result.error);
                    setProgress(
                        localId,
                        Math.round(((i + 1) / totalChunks) * 100),
                        file.name
                    );
                }

                // 3. Finalise: assemble chunks into an ir.attachment on the server.
                const finalizeResult = await jsonRpc("/chunk_upload/finalize", {
                    session_token,
                    thread_model: thread && thread.model,
                    thread_id: thread && thread.id,
                    is_pending: Boolean(composer),
                });
                if (finalizeResult.error) throw new Error(finalizeResult.error);

                // 4. Remove placeholder and hand off to the standard handler.
                if (uploadingAttachment.exists()) uploadingAttachment.delete();
                if ((composer && !composer.exists()) || (thread && !thread.exists())) return;

                const data = await this._onAttachmentUploaded({
                    attachmentData: finalizeResult,
                    composer,
                    thread,
                });
                if (data) {
                    (composer || thread).messaging.models["Attachment"].insert(data);
                }

            } catch (e) {
                if (uploadingAttachment.exists()) uploadingAttachment.delete();
                this.messaging.notify({
                    type: "danger",
                    message: e.message || _t("Chunked upload failed"),
                });
                // Best-effort abort on the server side.
                jsonRpc("/chunk_upload/abort", {}).catch(() => {});
            } finally {
                removeBar(localId);
                URL.revokeObjectURL(tmpURL);
            }
        },
    },
});
