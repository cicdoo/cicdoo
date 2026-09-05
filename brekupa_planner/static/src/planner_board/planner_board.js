/** @odoo-module **/

import { Component, mount, onWillStart, useState } from "@odoo/owl";
import { getTemplate } from "@web/core/templates";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { BrekupaStatusBadge } from "../common/status_badge";
import { rpc, toIsoDate, weekDays, WEEKDAY_LABELS, formatFloatTime } from "../common/api";

const UNASSIGNED = 0;
const PX_PER_HOUR = 44;

export class PlannerBoard extends Component {
    static template = "brekupa_planner.PlannerBoard";
    static components = { BrekupaStatusBadge };
    static props = { canPublish: { type: Boolean, optional: true } };

    setup() {
        this.formatFloatTime = formatFloatTime;
        this.weekdayLabels = WEEKDAY_LABELS;
        this.state = useState({
            weekStart: this.mondayOfCurrentWeek(),
            jobType: "all",
            engineers: [],
            jobs: [],
            loading: true,
            error: null,
            publishing: false,
            publishedAt: null,
            openJobId: null,
        });
        onWillStart(() => this.load());
    }

    mondayOfCurrentWeek() {
        return weekDays(new Date())[0];
    }

    get days() {
        return weekDays(this.state.weekStart);
    }

    get rows() {
        const rows = [...this.state.engineers];
        rows.push({ id: UNASSIGNED, name: _t("Unassigned"), color: "#9CA3AF" });
        return rows;
    }

    jobsFor(engineerId, day) {
        const iso = toIsoDate(day);
        return this.state.jobs.filter((job) => {
            if (job.date !== iso) {
                return false;
            }
            if (engineerId === UNASSIGNED) {
                return job.engineer_ids.length === 0;
            }
            return job.engineer_ids.includes(engineerId);
        });
    }

    blockStyle(job) {
        const height = Math.max(job.duration, 0.5) * PX_PER_HOUR;
        return `--o-brekupa-block-height: ${height}px;`;
    }

    async load() {
        this.state.loading = true;
        try {
            const days = this.days;
            const data = await rpc("/brekupa/planner/data", {
                date_from: toIsoDate(days[0]),
                date_to: toIsoDate(days[days.length - 1]),
                job_type: this.state.jobType === "all" ? null : this.state.jobType,
            });
            this.state.engineers = data.engineers;
            this.state.jobs = data.jobs;
            this.state.canPublish = data.can_publish;
            this.state.error = null;
        } catch (e) {
            this.state.error = _t("Unable to load the planning board.");
        } finally {
            this.state.loading = false;
        }
    }

    changeWeek(delta) {
        const d = new Date(this.state.weekStart);
        d.setDate(d.getDate() + delta * 7);
        this.state.weekStart = d;
        this.load();
    }

    setJobType(jobType) {
        this.state.jobType = jobType;
        this.load();
    }

    toggleJob(jobId) {
        this.state.openJobId = this.state.openJobId === jobId ? null : jobId;
    }

    get openJob() {
        return this.state.jobs.find((j) => j.id === this.state.openJobId) || null;
    }

    async toggleEquipmentConfirm(line) {
        line.confirmed_by_planner = !line.confirmed_by_planner;
        await rpc("/brekupa/planner/confirm_equipment", {
            line_id: line.id,
            confirmed: line.confirmed_by_planner,
        });
    }

    async publish() {
        this.state.publishing = true;
        try {
            const days = this.days;
            const result = await rpc("/brekupa/planner/publish", {
                date_from: toIsoDate(days[0]),
                date_to: toIsoDate(days[days.length - 1]),
            });
            this.state.publishedAt = result.published_at;
        } finally {
            this.state.publishing = false;
        }
    }
}

registry.category("services").add("brekupa_planner.planner_board", {
    start(env) {
        const target = document.getElementById("brekupa_planner_root");
        if (!target) {
            return;
        }
        const props = JSON.parse(target.dataset.props || "{}");
        mount(PlannerBoard, target, { env, props, getTemplate, dev: env.debug });
    },
});
