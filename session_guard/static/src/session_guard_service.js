/*
 * Proof of possession for unsafe requests. A no-op unless the server says
 * the current session is bound to a browser key (session.session_guard.pop_required).
 * The private key is a non-extractable CryptoKey kept in IndexedDB.
 */
import { browser } from "@web/core/browser/browser";
import { session } from "@web/session";

const DB_NAME = "odoo.session_guard";
const SAFE = new Set(["GET", "HEAD", "OPTIONS"]);

function openDb() {
    return new Promise((resolve, reject) => {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => req.result.createObjectStore("kv");
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
    });
}

async function idbGet(key) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
        const req = db.transaction("kv").objectStore("kv").get(key);
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
    });
}

async function idbPut(key, value) {
    const db = await openDb();
    return new Promise((resolve, reject) => {
        const tx = db.transaction("kv", "readwrite");
        tx.objectStore("kv").put(value, key);
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error);
    });
}

const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
const b64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));

async function sha256Hex(bytes) {
    return hex(await crypto.subtle.digest("SHA-256", bytes));
}

function bodyBytes(body, contentType) {
    if (/^(application\/x-www-form-urlencoded|multipart\/form-data)/i.test(contentType || "")) {
        return new Uint8Array();
    }
    if (typeof body === "string") {
        return new TextEncoder().encode(body);
    }
    if (body instanceof ArrayBuffer) {
        return new Uint8Array(body);
    }
    if (ArrayBuffer.isView(body)) {
        return new Uint8Array(body.buffer, body.byteOffset, body.byteLength);
    }
    return new Uint8Array();
}

async function proofHeader(method, url, body, contentType) {
    const key = await idbGet("device");
    const meta = await idbGet("meta");
    if (!key || !meta) {
        return null;
    }
    const target = new URL(url, location.href);
    const nonce = hex(crypto.getRandomValues(new Uint8Array(16)));
    const ts = Math.round(Date.now() + meta.offset);
    const message = [
        "v1",
        meta.identifier,
        nonce,
        String(ts),
        method.toUpperCase(),
        target.pathname + target.search,
        await sha256Hex(bodyBytes(body, contentType)),
    ].join("\n");
    const sig = await crypto.subtle.sign(
        { name: "ECDSA", hash: "SHA-256" },
        key.privateKey,
        new TextEncoder().encode(message)
    );
    return `v1.${ts}.${nonce}.${b64(sig)}`;
}

const isSameOrigin = (url) => new URL(url, location.href).origin === location.origin;

function install() {
    const info = session.session_guard;
    if (!info || !info.pop_required || !window.indexedDB || !crypto.subtle) {
        return;
    }
    idbPut("meta", {
        identifier: info.identifier,
        offset: info.server_time * 1000 - Date.now(),
    });

    const XHR = browser.XMLHttpRequest;
    const open = XHR.prototype.open;
    const send = XHR.prototype.send;
    const setRequestHeader = XHR.prototype.setRequestHeader;
    XHR.prototype.open = function (method, url, ...rest) {
        this._sg = { method, url: String(url) };
        return open.call(this, method, url, ...rest);
    };
    XHR.prototype.setRequestHeader = function (name, value) {
        if (this._sg && name.toLowerCase() === "content-type") {
            this._sg.contentType = value;
        }
        return setRequestHeader.call(this, name, value);
    };
    XHR.prototype.send = function (body) {
        const meta = this._sg;
        if (!meta || SAFE.has(meta.method.toUpperCase()) || !isSameOrigin(meta.url)) {
            return send.call(this, body);
        }
        proofHeader(meta.method, meta.url, body, meta.contentType)
            .then((header) => header && setRequestHeader.call(this, "X-Odoo-Session-Proof", header))
            .catch(() => {})
            .then(() => send.call(this, body));
    };

    const nativeFetch = browser.fetch.bind(browser);
    browser.fetch = async (input, init = {}) => {
        const url = typeof input === "string" ? input : input.url;
        const method = (init.method || (typeof input !== "string" && input.method) || "GET").toUpperCase();
        if (SAFE.has(method) || !isSameOrigin(url)) {
            return nativeFetch(input, init);
        }
        const headers = new Headers(init.headers || (typeof input !== "string" ? input.headers : {}));
        try {
            const header = await proofHeader(method, url, init.body, headers.get("content-type"));
            if (header) {
                headers.set("X-Odoo-Session-Proof", header);
            }
        } catch {
            // unsigned: the server decides
        }
        return nativeFetch(input, { ...init, headers });
    };

    // plain form posts: the body is not part of the proof for form content types
    document.addEventListener(
        "submit",
        (ev) => {
            const form = ev.target;
            if (ev.defaultPrevented || form.dataset.sgSigned || (form.method || "get").toLowerCase() === "get") {
                return;
            }
            // a form POST cannot carry a custom header: the server accepts the
            // proof as a hidden field as well
            ev.preventDefault();
            const action = form.getAttribute("action") || location.href;
            proofHeader(form.method, action, null, "application/x-www-form-urlencoded")
                .then((header) => {
                    if (header) {
                        const input = document.createElement("input");
                        input.type = "hidden";
                        input.name = "session_guard_proof";
                        input.value = header;
                        form.appendChild(input);
                    }
                })
                .catch(() => {})
                .then(() => {
                    form.dataset.sgSigned = "1";
                    form.submit();
                });
        },
        true
    );
}

install();
