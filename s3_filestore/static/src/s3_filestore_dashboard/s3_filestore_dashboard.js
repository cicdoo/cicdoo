/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService, useEffect } from "@web/core/utils/hooks";

const { Component } = owl;
const { useState, onWillStart } = owl.hooks;

class S3FilestoreDashboard extends Component {
    static template = "s3_filestore.Dashboard";

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.state = useState({ data: null });
        onWillStart(() => this.load());
        useEffect(
            () => {
                const timer = setInterval(() => this.load(), 5000);
                return () => clearInterval(timer);
            },
            () => []
        );
    }

    async load() {
        this.state.data = await this.orm.call("ir.attachment", "get_s3_sync_status", []);
    }

    async onSyncNow() {
        const result = await this.orm.call("ir.attachment", "trigger_s3_sync", []);
        this.notification.add(
            result.already_running
                ? "A sync is already running."
                : "Sync started in background — refresh to track progress.",
            { type: result.already_running ? "warning" : "success" }
        );
        await this.load();
    }

    async onSyncBack() {
        const result = await this.orm.call("ir.attachment", "trigger_s3_sync_back", []);
        this.notification.add(
            result.already_running
                ? "A sync back is already running."
                : "Sync back started in background — refresh to track progress.",
            { type: result.already_running ? "warning" : "success" }
        );
        await this.load();
    }

    async onRepairMetadata() {
        const result = await this.orm.call("ir.attachment", "trigger_s3_metadata_repair", []);
        this.notification.add(
            result.already_running
                ? "A metadata repair is already running."
                : "Metadata repair started in background — refresh to track progress.",
            { type: result.already_running ? "warning" : "success" }
        );
        await this.load();
    }

    async onCheckConsistency() {
        const result = await this.orm.call("ir.attachment", "trigger_s3_reconcile", []);
        this.notification.add(
            result.already_running
                ? "A consistency check is already running."
                : "Consistency check started in background — refresh to track progress.",
            { type: result.already_running ? "warning" : "success" }
        );
        await this.load();
    }

    async onRecomputeStats() {
        await this.orm.call("ir.attachment", "refresh_s3_stats_now", []);
        this.notification.add(
            "Recompute scheduled — numbers will update within a minute, click Refresh shortly.",
            { type: "success" }
        );
    }
}

registry.category("actions").add("s3_filestore_dashboard", S3FilestoreDashboard);
