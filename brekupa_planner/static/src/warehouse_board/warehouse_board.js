(function () {
    "use strict";

    document.querySelectorAll("[data-pick]").forEach(function (checkbox) {
        checkbox.addEventListener("change", function () {
            fetch("/brekupa/warehouse/pick", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    jsonrpc: "2.0",
                    method: "call",
                    params: {
                        line_id: checkbox.getAttribute("data-pick"),
                        picked: checkbox.checked,
                    },
                }),
            });
        });
    });
})();
