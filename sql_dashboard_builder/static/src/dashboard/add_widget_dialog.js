/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { Component, onWillStart, useState } from "@odoo/owl";

export class AddWidgetDialog extends Component {
    static template = "sql_dashboard_builder.AddWidgetDialog";
    static components = { Dialog };
    static props = {
        close: Function,
        dashboardId: Number,
        columnCount: Number,
        onAdded: Function,
    };

    setup() {
        this.orm = useService("orm");
        this.title = _t("Add Widget");
        this.state = useState({
            queries: [],
            queryId: null,
            widgetType: "table",
            columnIndex: 0,
            size: "m",
        });
        onWillStart(async () => {
            this.state.queries = await this.orm.searchRead(
                "sql.report.query",
                [],
                ["id", "name"]
            );
            if (this.state.queries.length) {
                this.state.queryId = this.state.queries[0].id;
            }
        });
    }

    get widgetTypes() {
        return [
            ["table", _t("Table")],
            ["kpi", _t("KPI")],
            ["bar", _t("Bar Chart")],
            ["line", _t("Line Chart")],
            ["pie", _t("Pie Chart")],
        ];
    }

    get columnChoices() {
        return Array.from({ length: this.props.columnCount }, (_, i) => i);
    }

    onChangeQuery(ev) {
        this.state.queryId = parseInt(ev.target.value, 10);
    }

    onChangeWidgetType(ev) {
        this.state.widgetType = ev.target.value;
    }

    onChangeColumn(ev) {
        this.state.columnIndex = parseInt(ev.target.value, 10);
    }

    onChangeSize(ev) {
        this.state.size = ev.target.value;
    }

    async onConfirm() {
        if (!this.state.queryId) {
            return;
        }
        const [widgetId] = await this.orm.create("sql.dashboard.widget", [
            {
                dashboard_id: this.props.dashboardId,
                query_id: this.state.queryId,
                widget_type: this.state.widgetType,
                column_index: this.state.columnIndex,
                size: this.state.size,
            },
        ]);
        const [payload] = await this.orm.call("sql.dashboard.widget", "get_widget_payload", [
            [widgetId],
        ]);
        this.props.onAdded(payload);
        this.props.close();
    }
}
