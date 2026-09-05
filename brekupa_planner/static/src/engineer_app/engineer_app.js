(function () {
    "use strict";

    function jsonRpc(url, params) {
        return fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ jsonrpc: "2.0", method: "call", params: params || {} }),
        });
    }

    function closeAllOverlays() {
        document.querySelectorAll(".o-brekupa-job-overlay").forEach(function (overlay) {
            overlay.classList.add("hidden");
        });
    }

    document.querySelectorAll("[data-job-toggle]").forEach(function (trigger) {
        trigger.addEventListener("click", function () {
            var id = trigger.getAttribute("data-job-toggle");
            var overlay = document.getElementById(id);
            if (!overlay) {
                return;
            }
            var wasHidden = overlay.classList.contains("hidden");
            closeAllOverlays();
            if (wasHidden) {
                overlay.classList.remove("hidden");
            }
        });
    });

    function showError(jobId, message) {
        var box = document.getElementById("job-error-" + jobId);
        if (box) {
            box.textContent = message;
            box.classList.remove("hidden");
        }
    }

    document.querySelectorAll("[data-set-state]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            var jobId = btn.getAttribute("data-job-id");
            var newState = btn.getAttribute("data-set-state");
            var reasonField = document.querySelector('[data-reason-field="' + jobId + '"]');
            var notesField = document.querySelector('[data-notes-field="' + jobId + '"]');
            var reason = reasonField ? reasonField.value.trim() : "";

            if ((newState === "done_orange" || newState === "done_red") && !reason) {
                showError(jobId, "Voeg een reden toe voordat je deze klus markeert.");
                return;
            }

            btn.disabled = true;
            jsonRpc("/brekupa/engineer/update_job", {
                job_id: jobId,
                vals: { state: newState, state_reason: reason, notes: notesField ? notesField.value : "" },
            }).then(function () {
                window.location.reload();
            });
        });
    });

    document.querySelectorAll("[data-notes-save]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            var jobId = btn.getAttribute("data-notes-save");
            var notesField = document.querySelector('[data-notes-field="' + jobId + '"]');
            btn.disabled = true;
            jsonRpc("/brekupa/engineer/update_job", {
                job_id: jobId,
                vals: { notes: notesField ? notesField.value : "" },
            }).then(function () {
                window.location.reload();
            });
        });
    });
})();
