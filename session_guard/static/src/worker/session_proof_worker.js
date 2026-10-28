/*
 * WebSocket worker: attach the proof of possession to the subscribe event.
 */
import { WebsocketWorker } from "@bus/workers/websocket_worker";

const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");

function idbGet(key) {
    return new Promise((resolve) => {
        const req = indexedDB.open("odoo.session_guard", 1);
        req.onupgradeneeded = () => req.result.createObjectStore("kv");
        req.onerror = () => resolve(null);
        req.onsuccess = () => {
            const get = req.result.transaction("kv").objectStore("kv").get(key);
            get.onsuccess = () => resolve(get.result);
            get.onerror = () => resolve(null);
        };
    });
}

async function wsProof() {
    const key = await idbGet("device");
    const meta = await idbGet("meta");
    if (!key || !meta) {
        return null;
    }
    const nonce = hex(crypto.getRandomValues(new Uint8Array(16)));
    const ts = Math.round(Date.now() + meta.offset);
    const empty = await crypto.subtle.digest("SHA-256", new Uint8Array());
    const message = ["v1", meta.identifier, nonce, String(ts), "WS", "/websocket", hex(empty)].join("\n");
    const sig = await crypto.subtle.sign(
        { name: "ECDSA", hash: "SHA-256" },
        key.privateKey,
        new TextEncoder().encode(message)
    );
    return `v1.${ts}.${nonce}.${btoa(String.fromCharCode(...new Uint8Array(sig)))}`;
}

const sendToServer = WebsocketWorker.prototype._sendToServer;
WebsocketWorker.prototype._sendToServer = function (message) {
    if (message && message.event_name === "subscribe") {
        wsProof()
            .catch(() => null)
            .then((proof) => {
                const data = proof ? { ...message.data, session_guard_proof: proof } : message.data;
                sendToServer.call(this, { ...message, data });
            });
        return;
    }
    return sendToServer.call(this, message);
};
