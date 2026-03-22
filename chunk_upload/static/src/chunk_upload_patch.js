/* @odoo-module */

import { _t } from "@web/core/l10n/translation";
import { patch } from "@web/core/utils/patch";
import { jsonrpc } from "@web/core/network/rpc_service";
import { Deferred } from "@web/core/utils/concurrency";
import { AttachmentUploadService } from "@mail/core/common/attachment_upload_service";
import { AttachmentUploader } from "@mail/core/common/attachment_uploader_hook";
import { FileUploader } from "@web/views/fields/file_handler";

// Helper equivalent to core's checkFileSize but with type guard for Files
function isValidFileType(self, file) {
    return typeof self.validFileType === "function" ? self.validFileType(file) : true;
}
import { getDataURLFromFile } from "@web/core/utils/urls";
import { session } from "@web/session";

// Runtime chunk size override (set from /chunk_upload/init response)
let runtimeChunkSizeMb = null;

/**
 * Chunk size in bytes.
 * Priority: runtimeChunkSizeMb (from init), else session param, else 90 MB.
 */
function getChunkSize() {
    const sessionMb = parseInt(session.chunk_upload_chunk_size_mb, 10);
    const mb = Number.isFinite(runtimeChunkSizeMb) && runtimeChunkSizeMb > 0
        ? runtimeChunkSizeMb
        : (Number.isFinite(sessionMb) && sessionMb > 0 ? sessionMb : 90);
    console.log('mb')
    console.log(mb)
    return mb * 1024 * 1024;
}

// Dedicated tmpId counter for chunked uploads to avoid colliding with core nextId
let chunkTmpId = -1000000;

function uploadChunk({ sessionToken, chunkIndex, chunk, filename, onProgress }) {
    const form = new FormData();
    form.append("csrf_token", odoo.csrf_token);
    form.append("session_token", sessionToken);
    form.append("chunk_index", String(chunkIndex));
    form.append("ufile", chunk, filename);

    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/chunk_upload/upload");
        xhr.upload.onprogress = (ev) => {
            if (!ev.lengthComputable || !onProgress) return;
            onProgress(ev.loaded);
        };
        xhr.onload = () => {
            if (xhr.status < 200 || xhr.status >= 300) {
                reject(new Error(
                    _t("Chunk %(index)s upload failed (HTTP %(status)s)", {
                        index: chunkIndex,
                        status: xhr.status,
                    })
                ));
            } else {
                const parsed = JSON.parse(xhr.responseText || "{}", (key, value) => value);
                if (parsed.error) {
                    reject(new Error(parsed.error));
                } else {
                    resolve(parsed);
                }
            }
        };
        xhr.onerror = () => reject(new Error(_t("Network error during chunk upload")));
        xhr.send(form);
    });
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
        const files = [...ev.target.files].filter((file) => isValidFileType(this, file));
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
// 3. Patch AttachmentUploadService.uploadFile
//    Files larger than getChunkSize() are split and sent through the chunk
//    endpoints instead of the single XHR path used by core uploadFile.
// ---------------------------------------------------------------------------
patch(AttachmentUploadService.prototype, {
    async uploadFile(hooker, file, options) {
        if (file instanceof File && file.size > getChunkSize()) {
            return this._chunkedUpload(hooker, file, options);
        }
        return super.uploadFile(...arguments);
    },

    async _chunkedUpload(hooker, file, options) {
        const chunkSize = getChunkSize();
        const tmpId = chunkTmpId--;
        const tmpURL = URL.createObjectURL(file);

        const thread = hooker?.thread;
        const composer = hooker?.composer;

        // Insert a placeholder attachment so the UI reflects the file immediately.
        this.uploadingAttachmentIds.add(tmpId);
        this.hookersByTmpId.set(tmpId, hooker);
        // Build a minimal upload-like object that satisfies all patches of
        // _makeAttachmentData (e.g. the voice_message module reads upload.data.get("voice")).
        const fakeUpload = {
            type: file.type,
            title: file.name,
            res_model: thread?.model,
            data: new FormData(),   // FormData.get() returns null for absent keys
        };
        const placeholderAttachment = this.store.Attachment.insert(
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
            // 1. Initialise the upload session (use provisional totalChunks with default chunk size)
            const provisionalChunkSize = getChunkSize();
            const provisionalTotalChunks = Math.ceil(file.size / provisionalChunkSize);
            const initResult = await jsonrpc("/chunk_upload/init", {
                filename: file.name,
                total_chunks: provisionalTotalChunks,
                file_size: file.size,
            });
            if (initResult.error) {
                throw new Error(initResult.error);
            }
            const { session_token, chunk_size_mb, total_chunks: serverTotalChunks } = initResult;
            if (Number.isFinite(chunk_size_mb) && chunk_size_mb > 0) {
                runtimeChunkSizeMb = chunk_size_mb;
            }

            // Recompute chunk size and totalChunks with server-aligned value
            const effectiveChunkSize = getChunkSize();
            const totalChunks = Number.isFinite(serverTotalChunks) && serverTotalChunks > 0
                ? serverTotalChunks
                : Math.ceil(file.size / effectiveChunkSize);

            // 2. Upload each chunk sequentially, updating progress after each one.
            for (let i = 0; i < totalChunks; i++) {
                const start = i * effectiveChunkSize;
                const chunk = file.slice(start, start + effectiveChunkSize);

                const bytesBeforeChunk = i * effectiveChunkSize;
                await uploadChunk({
                    sessionToken: session_token,
                    chunkIndex: i,
                    chunk,
                    filename: file.name,
                    onProgress: (chunkLoaded) => {
                        const uploaded = bytesBeforeChunk + chunkLoaded;
                        placeholderAttachment.chunkProgress = Math.min(
                            99,
                            Math.round((uploaded / file.size) * 100)
                        );
                    },
                });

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
            const finalizeResult = await jsonrpc("/chunk_upload/finalize", finalizeParams);
            if (finalizeResult.error) {
                throw new Error(finalizeResult.error);
            }
            // 4. Manually mirror the core post-load path (since _processLoaded is not public)
            const attachmentData = {
                ...finalizeResult,
                extension: file.name.split(".").pop(),
            };
            const attachment = this.store.Attachment.insert(attachmentData);
            // Reset placeholder card visuals
            placeholderAttachment.uploading = false;
            placeholderAttachment.isChunkedUpload = false;
            placeholderAttachment.chunkProgress = 0;
            if (composer) {
                const index = composer.attachments.findIndex(({ id }) => id === tmpId);
                if (index >= 0) {
                    composer.attachments[index] = attachment;
                } else {
                    composer.attachments.push(attachment);
                }
            }
            this.uploadingAttachmentIds.delete(tmpId);
            this.abortByAttachmentId.delete(tmpId);
            const deferred = this.deferredByAttachmentId.get(tmpId);
            if (deferred) {
                deferred.resolve(attachment);
                this.deferredByAttachmentId.delete(tmpId);
            }
            this.hookersByTmpId.delete(tmpId);

        } catch (e) {
            this.notificationService.add(
                e.message || _t("Chunked upload failed"),
                { type: "danger" }
            );
            def.resolve();
            // Core cleanup helper isn't exposed here; manually mirror its effects
            this.uploadingAttachmentIds.delete(tmpId);
            this.abortByAttachmentId.delete(tmpId);
            this.deferredByAttachmentId.delete(tmpId);
            this.hookersByTmpId.delete(tmpId);
        } finally {
            URL.revokeObjectURL(tmpURL);
        }

        return def;
    },
});
