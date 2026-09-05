/** @odoo-module **/

import { Component, mount, onWillStart, onWillDestroy, useState } from "@odoo/owl";
import { getTemplate } from "@web/core/templates";
import { registry } from "@web/core/registry";
import { WEEKDAY_LABELS } from "../common/api";

// The TV has nobody in front of it to click "refresh": poll gently instead.
// This is independent of the planner's manual-publish gate - it just means
// the kiosk picks up a newly-published snapshot within a few minutes.
const POLL_MS = 3 * 60 * 1000;

export class TvBoard extends Component {
    static template = "brekupa_planner.TvBoard";
    static props = { dataUrl: String };

    setup() {
        this.weekdayLabels = WEEKDAY_LABELS;
        this.state = useState({ jobs: [], publishedAt: null, loaded: false, error: null });
        onWillStart(() => this.load());
        this.timer = setInterval(() => this.load(), POLL_MS);
        onWillDestroy(() => clearInterval(this.timer));
    }

    async load() {
        try {
            const response = await fetch(this.props.dataUrl);
            if (!response.ok) {
                throw new Error("request failed");
            }
            const data = await response.json();
            this.state.jobs = data.jobs || [];
            this.state.publishedAt = data.published_at;
            this.state.error = null;
        } catch (e) {
            this.state.error = "Bord kon niet worden geladen.";
        } finally {
            this.state.loaded = true;
        }
    }

    get days() {
        const byDate = {};
        for (const job of this.state.jobs) {
            byDate[job.date] = byDate[job.date] || [];
            byDate[job.date].push(job);
        }
        return Object.keys(byDate).sort().map((date) => ({
            date,
            label: this.weekdayLabels[(new Date(date).getDay() + 6) % 7],
            jobs: byDate[date].sort((a, b) => a.start - b.start),
        }));
    }
}

registry.category("services").add("brekupa_planner.tv_board", {
    start(env) {
        const target = document.getElementById("brekupa_tv_board_root");
        if (!target) {
            return;
        }
        const props = JSON.parse(target.dataset.props || "{}");
        mount(TvBoard, target, { env, props, getTemplate, dev: env.debug });
    },
});
