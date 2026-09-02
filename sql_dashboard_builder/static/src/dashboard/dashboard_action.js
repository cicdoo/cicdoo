/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Layout } from "@web/search/layout";
import { browser } from "@web/core/browser/browser";
import { useService } from "@web/core/utils/hooks";
import { useSortable } from "@web/core/utils/sortable_owl";
import { Component, onWillStart, useRef, useState } from "@odoo/owl";
import { SqlDashboardWidgetRenderer } from "./widget_renderer";
import { AddWidgetDialog } from "./add_widget_dialog";

export class SqlDashboardAction extends Component {
    static template = "sql_dashboard_builder.DashboardAction";
    static components = { SqlDashboardWidgetRenderer, Layout };
    static props = {
        action: Object,
        actionId: { type: Number, optional: true },
        className: { type: String, optional: true },
        updateActionState: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.notification = useService("notification");
        this.dashboardId = this.props.action.params && this.props.action.params.dashboard_id;
        this.props.updateActionState?.({ dashboard_id: this.dashboardId });
        this.state = useState({
            name: "",
            columnCount: 2,
            columns: [],
            loaded: false,
        });

        onWillStart(() => this.loadDashboard());

        this.rootRef = useRef("root");
        useSortable({
            ref: this.rootRef,
            elements: ".o_sql_dashboard_widget",
            handle: ".card-header",
            cursor: "move",
            groups: ".o_sql_dashboard_column",
            connectGroups: true,
            onDrop: ({ element, previous, parent }) => {
                const fromColIdx = parseInt(element.parentElement.dataset.idx, 10);
                const fromIdx = parseInt(element.dataset.idx, 10);
                const toColIdx = parseInt(parent.dataset.idx, 10);
                const toIdx = previous ? parseInt(previous.dataset.idx, 10) + 1 : 0;
                this.moveWidget(fromColIdx, fromIdx, toColIdx, toIdx);
            },
        });
    }

    async loadDashboard() {
        if (!this.dashboardId) {
            return;
        }
        const data = await this.orm.call("sql.dashboard.dashboard", "get_dashboard_data", [
            this.dashboardId,
        ]);
        this.state.name = data.name;
        this.state.columnCount = data.column_count || 1;
        this.buildColumns(data.widgets);
        this.state.loaded = true;
        if (this.env.config && this.env.config.setDisplayName) {
            this.env.config.setDisplayName(data.name);
        }
    }

    buildColumns(widgets) {
        const columns = Array.from({ length: this.state.columnCount }, () => []);
        for (const w of widgets) {
            const idx = Math.min(Math.max(w.column_index, 0), columns.length - 1);
            columns[idx].push(w);
        }
        this.state.columns = columns;
    }

    moveWidget(fromColIdx, fromIdx, toColIdx, toIdx) {
        const fromCol = this.state.columns[fromColIdx];
        const widget = fromCol[fromIdx];
        if (!widget) {
            return;
        }
        if (fromColIdx === toColIdx) {
            if (fromIdx === toIdx) {
                return;
            }
            if (fromIdx < toIdx) {
                fromCol.splice(toIdx + 1, 0, widget);
                fromCol.splice(fromIdx, 1);
            } else {
                fromCol.splice(fromIdx, 1);
                fromCol.splice(toIdx, 0, widget);
            }
        } else {
            fromCol.splice(fromIdx, 1);
            this.state.columns[toColIdx].splice(toIdx, 0, widget);
        }
        this.persistLayout();
    }

    persistLayout() {
        this.state.columns.forEach((col, colIdx) => {
            col.forEach((w, seq) => {
                w.column_index = colIdx;
                w.sequence = seq;
                this.orm.write("sql.dashboard.widget", [w.id], {
                    column_index: colIdx,
                    sequence: seq,
                });
            });
        });
    }

    async setWidgetSize(widget, ev) {
        const size = ev.target.value;
        widget.size = size;
        await this.orm.write("sql.dashboard.widget", [widget.id], { size });
    }

    get columnRange() {
        return Array.from({ length: this.state.columnCount }, (_, i) => i);
    }

    get renderSegments() {
        const segments = [];
        this.state.columns.forEach((column, column_index) => {
            let current = null;
            column.forEach((widget, widget_index) => {
                const isFull = widget.size === "full";
                if (!current || isFull) {
                    current = { column_index, isFull, items: [] };
                    segments.push(current);
                }
                current.items.push({ widget, widget_index });
                if (isFull) {
                    current = null;
                }
            });
        });
        return segments;
    }

    onChangeWidgetColumn(colIdx, idx, ev) {
        const toColIdx = parseInt(ev.target.value, 10);
        if (toColIdx === colIdx) {
            return;
        }
        const toIdx = this.state.columns[toColIdx].length;
        this.moveWidget(colIdx, idx, toColIdx, toIdx);
    }

    onChangePosition(colIdx, idx, ev) {
        const toIdx = parseInt(ev.target.value, 10);
        this.moveWidget(colIdx, idx, colIdx, toIdx);
    }

    async removeWidget(colIdx, idx) {
        const widget = this.state.columns[colIdx][idx];
        this.state.columns[colIdx].splice(idx, 1);
        await this.orm.unlink("sql.dashboard.widget", [widget.id]);
    }

    async refreshWidget(colIdx, idx) {
        const widget = this.state.columns[colIdx][idx];
        widget.data = await this.orm.call("sql.dashboard.widget", "get_widget_data", [widget.id]);
    }

    openAddWidget() {
        this.dialog.add(AddWidgetDialog, {
            dashboardId: this.dashboardId,
            columnCount: this.state.columnCount,
            onAdded: (widget) => {
                const idx = Math.min(Math.max(widget.column_index, 0), this.state.columns.length - 1);
                this.state.columns[idx].push(widget);
            },
        });
    }

    async editWidget(colIdx, idx) {
        const widget = this.state.columns[colIdx][idx];
        const [initial] = await this.orm.read("sql.dashboard.widget", [widget.id], [
            "query_id", "widget_type", "column_index", "size", "config", "title",
        ]);
        initial.query_id = initial.query_id && initial.query_id[0];
        this.dialog.add(AddWidgetDialog, {
            dashboardId: this.dashboardId,
            columnCount: this.state.columnCount,
            editWidgetId: widget.id,
            initial,
            onSaved: (payload) => {
                this.state.columns[colIdx].splice(idx, 1);
                const newIdx = Math.min(Math.max(payload.column_index, 0), this.state.columns.length - 1);
                this.state.columns[newIdx].splice(payload.sequence, 0, payload);
            },
        });
    }

    get sizeLabel() {
        return _t("Size");
    }

    async openShares() {
        const action = await this.orm.call(
            "sql.dashboard.dashboard", "action_view_shares", [this.dashboardId]
        );
        this.action.doAction(action);
    }

    async copyShareLink() {
        const result = await this.orm.call(
            "sql.dashboard.dashboard", "action_quick_share", [this.dashboardId]
        );
        try {
            await browser.navigator.clipboard.writeText(result.url);
            this.notification.add(_t("Share link copied to clipboard."), { type: "success" });
        } catch {
            this.notification.add(result.url, {
                type: "info", sticky: true, title: _t("Share link"),
            });
        }
    }
}

registry.category("actions").add("sql_dashboard.dashboard", SqlDashboardAction);
