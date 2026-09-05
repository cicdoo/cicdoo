(function () {
    "use strict";

    // The TV has nobody in front of it to click "refresh": poll gently
    // instead. Independent of the planner's manual-publish gate - this just
    // means the kiosk picks up a newly-published snapshot within a few minutes.
    var POLL_MS = 3 * 60 * 1000;
    var WEEKDAY_LABELS = ["Ma", "Di", "Wo", "Do", "Vr", "Za", "Zo"];

    var scriptTag = document.getElementById("brekupa-tv-board");
    var dataUrl = scriptTag ? scriptTag.getAttribute("data-url") : null;
    var columns = document.getElementById("brekupa-tv-columns");
    var footer = document.getElementById("brekupa-tv-footer");

    function escapeHtml(value) {
        return String(value == null ? "" : value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function groupByDay(jobs) {
        var byDate = {};
        jobs.forEach(function (job) {
            byDate[job.date] = byDate[job.date] || [];
            byDate[job.date].push(job);
        });
        return Object.keys(byDate).sort().map(function (date) {
            var weekday = date ? (new Date(date).getDay() + 6) % 7 : 0;
            var dayJobs = byDate[date].slice().sort(function (a, b) { return a.start - b.start; });
            return { date: date, label: WEEKDAY_LABELS[weekday], jobs: dayJobs };
        });
    }

    function jobRowHtml(job) {
        var color = escapeHtml(job.state_color);
        return `
            <div class="mb-2 flex items-center gap-3 rounded border-l-[6px] bg-gray-50 p-2" style="border-left-color: ${color};">
                <i class="bi ${escapeHtml(job.state_icon)}" style="color: ${color};"></i>
                <span class="min-w-0 font-bold lg:min-w-[8rem]">${escapeHtml(job.engineer)}</span>
                <span>${escapeHtml(job.city)}</span>
            </div>`;
    }

    function dayColumnHtml(day) {
        var rows = day.jobs.length ? day.jobs.map(jobRowHtml).join("") : '<div class="text-gray-400">-</div>';
        return `
            <div class="min-w-0 flex-1">
                <h2 class="border-b-2 border-gray-200 pb-1 text-3xl font-bold lg:text-[2.6rem]">${escapeHtml(day.label)}</h2>
                ${rows}
            </div>`;
    }

    function render(data) {
        if (!columns) {
            return;
        }
        var days = groupByDay(data.jobs || []);
        columns.innerHTML = days.map(dayColumnHtml).join("");
        if (footer && data.published_at) {
            footer.textContent = "Laatste update: " + new Date(data.published_at).toLocaleString();
        }
    }

    function load() {
        if (!dataUrl) {
            return;
        }
        fetch(dataUrl)
            .then(function (response) { return response.json(); })
            .then(render)
            .catch(function () {});
    }

    load();
    setInterval(load, POLL_MS);
})();
