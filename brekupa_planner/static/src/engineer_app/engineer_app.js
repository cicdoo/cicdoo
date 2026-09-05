/** @odoo-module **/

import { Component, mount, onWillStart, useState } from "@odoo/owl";
import { getTemplate } from "@web/core/templates";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { BrekupaStatusBadge } from "../common/status_badge";
import { rpc, formatFloatTime, toIsoDate } from "../common/api";

export class EngineerApp extends Component {
    static template = "brekupa_planner.EngineerApp";
    static components = { BrekupaStatusBadge };
    static props = {};

    setup() {
        this.formatFloatTime = formatFloatTime;
        this.state = useState({
            jobs: [],
            loading: true,
            error: null,
            openJobId: null,
            reasonDraft: "",
            notesDraft: "",
            saving: false,
        });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        try {
            const data = await rpc("/brekupa/engineer/data");
            this.state.jobs = data.jobs.sort((a, b) => (a.date + a.start).localeCompare(b.date + b.start));
            this.state.error = null;
        } catch (e) {
            this.state.error = _t("Unable to load your jobs.");
        } finally {
            this.state.loading = false;
        }
    }

    get todayIso() {
        return toIsoDate(new Date());
    }

    get todaysJobs() {
        return this.state.jobs.filter((j) => j.date === this.todayIso);
    }

    get upcomingJobs() {
        return this.state.jobs.filter((j) => j.date > this.todayIso);
    }

    get openJob() {
        return this.state.jobs.find((j) => j.id === this.state.openJobId) || null;
    }

    openJobDetail(job) {
        this.state.openJobId = job.id;
        this.state.reasonDraft = job.state_reason || "";
        this.state.notesDraft = job.notes || "";
    }

    closeDetail() {
        this.state.openJobId = null;
    }

    async setState(newState) {
        const job = this.openJob;
        if (!job) {
            return;
        }
        if ((newState === "done_orange" || newState === "done_red") && !this.state.reasonDraft.trim()) {
            this.state.error = _t("Please add a reason before flagging this job.");
            return;
        }
        this.state.saving = true;
        try {
            await rpc("/brekupa/engineer/update_job", {
                job_id: job.id,
                vals: { state: newState, state_reason: this.state.reasonDraft, notes: this.state.notesDraft },
            });
            job.state = newState;
            job.state_reason = this.state.reasonDraft;
            job.notes = this.state.notesDraft;
            this.state.error = null;
        } finally {
            this.state.saving = false;
        }
    }

    async saveNotes() {
        const job = this.openJob;
        if (!job) {
            return;
        }
        this.state.saving = true;
        try {
            await rpc("/brekupa/engineer/update_job", {
                job_id: job.id,
                vals: { notes: this.state.notesDraft },
            });
            job.notes = this.state.notesDraft;
        } finally {
            this.state.saving = false;
        }
    }
}

registry.category("services").add("brekupa_planner.engineer_app", {
    start(env) {
        const target = document.getElementById("brekupa_engineer_root");
        if (!target) {
            return;
        }
        const props = JSON.parse(target.dataset.props || "{}");
        mount(EngineerApp, target, { env, props, getTemplate, dev: env.debug });
    },
});
