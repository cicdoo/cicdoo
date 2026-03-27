/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { session } from "@web/session";
import { FileUploader } from "@mail/components/file_uploader/file_uploader";
import { replace } from "@mail/model/model_field_command";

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
// Per-attachment progress bar — inserted above the attachment element
// ---------------------------------------------------------------------------

/**
 * Create or update a progress bar directly above the attachment element
 * identified by `localId`.
 */
function setProgress(localId, pct, filename) {
    const target = document.querySelector(
        `[data-id="${CSS.escape(localId)}"]`
    );
    if (!target) return;

    // The attachment wrapper (<AttachmentImage> or <AttachmentCard>) sits
    // inside an element with class o_AttachmentList_attachment.  We want
    // the bar to span the full width of the list, so we insert it as a
    // sibling of the attachment wrapper's parent if possible.
    let anchor = target.closest(".o_AttachmentList_attachment");
    if (!anchor) {
        anchor = target;
    }
    const parent = anchor.parentNode;
    if (!parent) return;

    // Reuse or create the bar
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
        <div class="o-chunk-bar-track"><div class="o-chunk-bar-fill" style="width:${pct}%"></div></div>
    `;
}

function removeBar(localId) {
    const old = document.querySelector(
        `.o-chunk-progress-bar[data-for="${CSS.escape(localId)}"]`
    );
    if (old) {
        old.remove();
    }
}

// ---------------------------------------------------------------------------
// Patch FileUploader._performUpload
// ---------------------------------------------------------------------------
patch(
    FileUploader.prototype,
    "chunk_upload/_performUpload",
    {
        async _performUpload({ composer, files, thread }) {
            const uploadingAttachments = new Map();
            for (const file of files) {
                uploadingAttachments.set(
                    file,
                    this.messaging.models["mail.attachment"].insert({
                        composer: composer && replace(composer),
                        filename: file.name,
                        id: this._geAttachmentNextTemporaryId(),
                        isUploading: true,
                        mimetype: file.type,
                        name: file.name,
                        originThread:
                            !composer && thread ? replace(thread) : undefined,
                    })
                );
            }
            for (const file of files) {
                const uploadingAttachment = uploadingAttachments.get(file);
                if (!uploadingAttachment.exists()) {
                    continue;
                }
                if (
                    (composer && !composer.exists()) ||
                    (thread && !thread.exists())
                ) {
                    return;
                }
                if (file.size > getChunkSize()) {
                    await this._chunkedUploadFile({
                        composer,
                        file,
                        thread,
                        uploadingAttachment,
                    });
                } else {
                    try {
                        const response = await this.env.browser.fetch(
                            "/mail/attachment/upload",
                            {
                                method: "POST",
                                body: this._createFormData({
                                    composer,
                                    file,
                                    thread,
                                }),
                                signal: uploadingAttachment
                                    .uploadingAbortController.signal,
                            }
                        );
                        const attachmentData = await response.json();
                        if (uploadingAttachment.exists()) {
                            uploadingAttachment.delete();
                        }
                        if (
                            (composer && !composer.exists()) ||
                            (thread && !thread.exists())
                        ) {
                            return;
                        }
                        this._onAttachmentUploaded({
                            attachmentData,
                            composer,
                            thread,
                        });
                    } catch (e) {
                        if (e.name !== "AbortError") {
                            throw e;
                        }
                    }
                }
            }
            this._fileInputRef.el.value = "";
        },

        _geAttachmentNextTemporaryId() {
            if (!this.__chunkTmpId) {
                this.__chunkTmpId = 0;
            }
            this.__chunkTmpId -= 1;
            return this.__chunkTmpId;
        },

        async _chunkedUploadFile({
            composer,
            file,
            thread,
            uploadingAttachment,
        }) {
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
                if (initResult.error) {
                    throw new Error(initResult.error);
                }
                const { session_token } = initResult;

                setProgress(localId, 0, file.name);

                // 2. Upload each chunk sequentially with XHR progress.
                for (let i = 0; i < totalChunks; i++) {
                    const start = i * chunkSize;
                    const chunk = file.slice(start, start + chunkSize);
                    const bytesBeforeChunk = i * chunkSize;

                    const result = await new Promise((resolve, reject) => {
                        const xhr = new XMLHttpRequest();
                        xhr.open("POST", "/chunk_upload/upload");

                        xhr.upload.onprogress = (ev) => {
                            if (!ev.lengthComputable) return;
                            const uploaded = bytesBeforeChunk + ev.loaded;
                            const pct = Math.min(
                                99,
                                Math.round((uploaded / file.size) * 100)
                            );
                            setProgress(localId, pct, file.name);
                        };

                        xhr.onload = () => {
                            if (xhr.status < 200 || xhr.status >= 300) {
                                reject(
                                    new Error(
                                        `Chunk ${i} upload failed (HTTP ${xhr.status})`
                                    )
                                );
                            } else {
                                resolve(JSON.parse(xhr.responseText));
                            }
                        };

                        xhr.onerror = () =>
                            reject(
                                new Error(
                                    _t("Network error during chunk upload")
                                )
                            );

                        const form = new FormData();
                        form.append("csrf_token", odoo.csrf_token);
                        form.append("session_token", session_token);
                        form.append("chunk_index", String(i));
                        form.append("ufile", chunk, file.name);
                        xhr.send(form);
                    });

                    if (result.error) {
                        throw new Error(result.error);
                    }

                    setProgress(
                        localId,
                        Math.round(((i + 1) / totalChunks) * 100),
                        file.name
                    );
                }

                // 3. Finalise: assemble chunks into an ir.attachment.
                const finalizeResult = await jsonRpc("/chunk_upload/finalize", {
                    session_token,
                    thread_model: thread && thread.model,
                    thread_id: thread && thread.id,
                    is_pending: Boolean(composer),
                });
                if (finalizeResult.error) {
                    throw new Error(finalizeResult.error);
                }

                // 4. Hand off to the standard post-upload handler.
                if (uploadingAttachment.exists()) {
                    uploadingAttachment.delete();
                }
                if (
                    (composer && !composer.exists()) ||
                    (thread && !thread.exists())
                ) {
                    return;
                }
                this._onAttachmentUploaded({
                    attachmentData: finalizeResult,
                    composer,
                    thread,
                });
            } catch (e) {
                if (uploadingAttachment.exists()) {
                    uploadingAttachment.delete();
                }
                this.env.services["notification"].notify({
                    type: "danger",
                    message: e.message || _t("Chunked upload failed"),
                });
            } finally {
                removeBar(localId);
                URL.revokeObjectURL(tmpURL);
            }
        },
    }
);
