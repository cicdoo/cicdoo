import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { rpc } from "@web/core/network/rpc";
import { Deferred } from "@web/core/utils/concurrency";
import { AttachmentUploadService } from "@mail/core/common/attachment_upload_service";
import { AttachmentUploader } from "@mail/core/common/attachment_uploader_hook";
import { FileUploader } from "@web/views/fields/file_handler";
import { getDataURLFromFile } from "@web/core/utils/urls";
import { session } from "@web/session";

/**
 * Chunk size in bytes.
 * Reads `chunk_upload_chunk_size_mb` from the Odoo session (set via
 * Settings → Technical → System Parameters → chunk_upload.chunk_size_mb).
 * Falls back to 90 MB so the default stays under Cloudflare's 100 MB limit.
 */
function getChunkSize() {
    const mb = session.chunk_upload_chunk_size_mb;
    return (mb && mb > 0 ? mb : 30) * 1024 * 1024;
}

// ---------------------------------------------------------------------------
// 1. Patch FileUploader.onFileChange
//    - Remove the frontend file-size gate (it blocks files > session.max_file_upload_size
//      which Cloudflare sets to ~128 MB, but we handle large files via chunking).
//    - For files larger than getChunkSize(), skip the expensive base64 round-trip
//      (file → base64 → File again) and pass the raw File directly via onUploaded.
// ---------------------------------------------------------------------------
patch(FileUploader.prototype, {
    async onFileChange(ev) {
        const files = [...ev.target.files].filter((file) => this.validFileType(file));
        if (!files.length) {
            return;
        }
        const { target } = ev;
        for (const file of files) {
            // Skip checkFileSize — chunked upload handles the actual size constraint.
            this.state.isUploading = true;
            try {
                if (file.size > getChunkSize()) {
                    // Large file: pass the raw File to avoid a ~1.3× memory spike
                    // from base64 encoding. AttachmentUploader.uploadData is also
                    // patched below to accept this shape.
                    await this.props.onUploaded({
                        name: file.name,
                        size: file.size,
                        type: file.type,
                        file,          // raw File — bypasses base64 conversion
                        objectUrl: file.type === "application/pdf" ? URL.createObjectURL(file) : null,
                    });
                } else {
                    // Small file: original behaviour (base64 data URL).
                    const data = await getDataURLFromFile(file);
                    if (!file.size) {
                        console.warn(`Error while uploading file : ${file.name}`);
                        this.notification.add(
                            _t("There was a problem while uploading your file."),
                            { type: "danger" }
                        );
                    }
                    await this.props.onUploaded({
                        name: file.name,
                        size: file.size,
                        type: file.type,
                        data: data.split(",")[1],
                        objectUrl: file.type === "application/pdf" ? URL.createObjectURL(file) : null,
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
// 2. Patch AttachmentUploader.uploadData
//    Accepts the new { file } shape emitted above so large files skip the
//    dataUrlToBlob conversion entirely.
// ---------------------------------------------------------------------------
patch(AttachmentUploader.prototype, {
    uploadData({ data, file, name, type }, options) {
        if (file instanceof File) {
            // Large-file fast path: raw File already available.
            return this.uploadFile(file, options);
        }
        // Original path: reconstruct File from base64 data URL.
        return super.uploadData({ data, name, type }, options);
    },
});

// ---------------------------------------------------------------------------
// 3. Patch AttachmentUploadService.upload
//    Files larger than getChunkSize() are split and sent through the chunk
//    endpoints instead of a single XHR request.
// ---------------------------------------------------------------------------
patch(AttachmentUploadService.prototype, {
    async upload(thread, composer, file, options) {
        if (file.size <= getChunkSize()) {
            return super.upload(...arguments);
        }
        return this._chunkedUpload(thread, composer, file, options);
    },

    async _chunkedUpload(thread, composer, file, options) {
        const chunkSize = getChunkSize();
        const tmpId = this.nextId--;
        const tmpURL = URL.createObjectURL(file);

        // Insert a placeholder attachment so the UI reflects the file immediately.
        this.uploadingAttachmentIds.add(tmpId);
        this.targetsByTmpId.set(tmpId, { composer, thread });
        // Build a minimal upload-like object that satisfies all patches of
        // _makeAttachmentData (e.g. the voice_message module reads upload.data.get("voice")).
        const fakeUpload = {
            type: file.type,
            title: file.name,
            res_model: thread?.model,
            data: new FormData(),   // FormData.get() returns null for absent keys
        };
        const placeholderAttachment = this.store["ir.attachment"].insert(
            this._makeAttachmentData(fakeUpload, tmpId, composer ? undefined : thread, tmpURL)
        );
        if (composer) {
            composer.attachments.push(placeholderAttachment);
        }

        const def = new Deferred();
        this.deferredByAttachmentId.set(tmpId, def);
        // Chunked uploads do not support mid-transfer abort — no-op for now.
        this.abortByAttachmentId.set(tmpId, () => {});

        // Mark the placeholder as a chunked upload so the template can render
        // a progress ring instead of the default spinner.
        placeholderAttachment.isChunkedUpload = true;
        placeholderAttachment.chunkProgress = 0;

        try {
            const totalChunks = Math.ceil(file.size / chunkSize);

            // 1. Initialise the upload session. Thread info is sent here (not
            //    only at finalize) so the server can authorise the caller
            //    against the target thread before any chunk is stored.
            const initResult = await rpc("/chunk_upload/init", {
                filename: file.name,
                total_chunks: totalChunks,
                thread_model: thread?.model,
                thread_id: thread?.id,
                is_pending: Boolean(composer),
            });
            if (initResult.error) {
                throw new Error(initResult.error);
            }
            const { session_token } = initResult;

            // 2. Upload each chunk sequentially, updating progress after each one.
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
                        if (!ev.lengthComputable) return;
                        const uploaded = bytesBeforeChunk + ev.loaded;
                        placeholderAttachment.chunkProgress = Math.min(
                            99,
                            Math.round((uploaded / file.size) * 100)
                        );
                    };
                    xhr.onload = () => {
                        if (xhr.status < 200 || xhr.status >= 300) {
                            reject(new Error(
                                _t("Chunk %(index)s upload failed (HTTP %(status)s)", {
                                    index: i,
                                    status: xhr.status,
                                })
                            ));
                        } else {
                            resolve(JSON.parse(xhr.responseText));
                        }
                    };
                    xhr.onerror = () => reject(new Error(_t("Network error during chunk upload")));
                    xhr.send(form);
                });
                if (result.error) {
                    throw new Error(result.error);
                }

                // Snap to the exact completed-chunk percentage after each chunk finishes.
                placeholderAttachment.chunkProgress = Math.round(((i + 1) / totalChunks) * 100);
            }

            // 3. Finalise: assemble chunks into an ir.attachment on the server.
            const finalizeParams = {
                session_token,
                thread_model: thread?.model,
                thread_id: thread?.id,
                is_pending: Boolean(composer),
            };
            if (options?.activity) {
                finalizeParams.activity_id = options.activity.id;
            }
            const finalizeResult = await rpc("/chunk_upload/finalize", finalizeParams);
            if (finalizeResult.error) {
                throw new Error(finalizeResult.error);
            }

            // 4. Hand off to the standard post-load handler so the store,
            //    composer attachment list, and deferred update identically
            //    to a normal upload.
            this._processLoaded(thread, composer, { data: finalizeResult }, tmpId, def);

        } catch (e) {
            this.notificationService.add(
                e.message || _t("Chunked upload failed"),
                { type: "danger" }
            );
            def.resolve();
            this._cleanupUploading(tmpId);
        } finally {
            URL.revokeObjectURL(tmpURL);
        }

        return def;
    },
});
