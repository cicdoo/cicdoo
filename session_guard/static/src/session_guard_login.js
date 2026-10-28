/*
 * Login form: create the browser key, sign the one-time challenge and send the
 * public key with the credentials. No-op unless the server printed a challenge.
 */
const DB_NAME = "odoo.session_guard";

function idbPut(key, value) {
    return new Promise((resolve, reject) => {
        const req = indexedDB.open(DB_NAME, 1);
        req.onupgradeneeded = () => req.result.createObjectStore("kv");
        req.onerror = () => reject(req.error);
        req.onsuccess = () => {
            const tx = req.result.transaction("kv", "readwrite");
            tx.objectStore("kv").put(value, key);
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
        };
    });
}

const b64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));

document.addEventListener("DOMContentLoaded", () => {
    const challengeEl = document.getElementById("sg_challenge");
    if (!challengeEl || !challengeEl.value || !window.indexedDB || !crypto.subtle) {
        return;
    }
    const form = challengeEl.closest("form");
    form.addEventListener("submit", async (ev) => {
        if (form.dataset.sgSigned) {
            return;
        }
        ev.preventDefault();
        ev.stopImmediatePropagation();
        try {
            const pair = await crypto.subtle.generateKey(
                { name: "ECDSA", namedCurve: "P-256" },
                false,
                ["sign", "verify"]
            );
            const spki = await crypto.subtle.exportKey("spki", pair.publicKey);
            const sig = await crypto.subtle.sign(
                { name: "ECDSA", hash: "SHA-256" },
                pair.privateKey,
                new TextEncoder().encode("v1-login\n" + challengeEl.value)
            );
            await idbPut("device", { privateKey: pair.privateKey, publicKey: pair.publicKey });
            for (const [name, value] of [["sg_pop_spki", b64(spki)], ["sg_pop_sig", b64(sig)]]) {
                const input = document.createElement("input");
                input.type = "hidden";
                input.name = name;
                input.value = value;
                form.appendChild(input);
            }
        } catch {
            // the server refuses the login if a proof is required
        }
        form.dataset.sgSigned = "1";
        form.requestSubmit ? form.requestSubmit() : form.submit();
    });
});
