/** @odoo-module **/

import { Component, mount, onWillStart, useState } from "@odoo/owl";
import { getTemplate } from "@web/core/templates";
import { registry } from "@web/core/registry";
import { SqlDashboardWidgetRenderer } from "../dashboard/widget_renderer";

export class PublicDashboard extends Component {
    static template = "sql_dashboard_builder.PublicDashboard";
    static components = { SqlDashboardWidgetRenderer };
    static props = { dataUrl: String };

    setup() {
        this.state = useState({
            name: "",
            columns: [],
            loaded: false,
            error: null,
        });
        onWillStart(() => this.load());
    }

    async load() {
        try {
            const response = await fetch(this.props.dataUrl);
            if (!response.ok) {
                throw new Error("request failed");
            }
            const data = await response.json();
            this.state.name = data.name || "";
            this.state.columns = this.buildColumns(data.widgets || [], data.column_count || 1);
        } catch (e) {
            this.state.error = "Unable to load this dashboard.";
        } finally {
            this.state.loaded = true;
        }
    }

    buildColumns(widgets, columnCount) {
        const columns = Array.from({ length: columnCount }, () => []);
        for (const w of widgets) {
            const idx = Math.min(Math.max(w.column_index, 0), columns.length - 1);
            columns[idx].push(w);
        }
        return columns;
    }

    get renderSegments() {
        const segments = [];
        this.state.columns.forEach((column, column_index) => {
            let current = null;
            column.forEach((widget) => {
                const isFull = widget.size === "full";
                if (!current || isFull) {
                    current = { column_index, isFull, items: [] };
                    segments.push(current);
                }
                current.items.push({ widget });
                if (isFull) {
                    current = null;
                }
            });
        });
        return segments;
    }
}

registry.category("services").add("sql_dashboard.public_dashboard", {
    start(env) {
        const target = document.getElementById("sql_dashboard_public_root");
        if (!target) {
            return;
        }
        const props = JSON.parse(target.dataset.props || "{}");
        mount(PublicDashboard, target, { env, props, getTemplate, dev: env.debug });
    },
});
