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

    // Click on the dimmed backdrop (not the card itself) closes the overlay.
    document.querySelectorAll(".o-brekupa-job-overlay").forEach(function (overlay) {
        overlay.addEventListener("click", function (ev) {
            if (ev.target === overlay) {
                overlay.classList.add("hidden");
            }
        });
    });

    document.querySelectorAll("[data-equipment-confirm]").forEach(function (checkbox) {
        checkbox.addEventListener("change", function () {
            jsonRpc("/brekupa/planner/confirm_equipment", {
                line_id: checkbox.getAttribute("data-equipment-confirm"),
                confirmed: checkbox.checked,
            });
        });
    });

    document.querySelectorAll("[data-assign-save]").forEach(function (btn) {
        btn.addEventListener("click", function () {
            var jobId = btn.getAttribute("data-assign-save");
            var overlay = document.getElementById("job-detail-" + jobId);
            if (!overlay) {
                return;
            }
            var engineerIds = Array.from(overlay.querySelectorAll("[data-assign-engineer]:checked"))
                .map(function (cb) { return parseInt(cb.value, 10); });
            jsonRpc("/brekupa/planner/assign", {
                job_id: jobId,
                engineer_ids: engineerIds,
                planned_date: overlay.querySelector("[data-assign-date]").value,
                planned_start: overlay.querySelector("[data-assign-start]").value,
                planned_duration: overlay.querySelector("[data-assign-duration]").value,
            }).then(function () { window.location.reload(); });
        });
    });

    var publishBtn = document.getElementById("brekupa-publish-btn");
    if (publishBtn) {
        publishBtn.addEventListener("click", function () {
            publishBtn.disabled = true;
            publishBtn.textContent = "Publiceren...";
            jsonRpc("/brekupa/planner/publish", {
                date_from: publishBtn.getAttribute("data-date-from"),
                date_to: publishBtn.getAttribute("data-date-to"),
            }).then(function () {
                window.location.reload();
            });
        });
    }
})();
