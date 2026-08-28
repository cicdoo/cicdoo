/** @odoo-module **/

import { loadBundle } from "@web/core/assets";
import { getColor } from "@web/core/colors/colors";
import { formatFloat, formatPercentage } from "@web/views/fields/formatters";
import { Component, onWillStart, onWillUpdateProps, useEffect, useRef } from "@odoo/owl";

export class SqlDashboardWidgetRenderer extends Component {
    static template = "sql_dashboard_builder.WidgetRenderer";
    static props = {
        widget: Object,
    };

    setup() {
        this.canvasRef = useRef("canvas");
        this.chart = null;
        onWillStart(() => this.isChart() && loadBundle("web.chartjs_lib"));
        onWillUpdateProps((nextProps) => {
            if (this.isChart(nextProps.widget)) {
                loadBundle("web.chartjs_lib");
            }
        });
        useEffect(
            () => {
                if (this.isChart()) {
                    this.renderChart();
                }
                return () => this.chart && this.chart.destroy();
            },
            () => [this.canvasRef.el, JSON.stringify(this.props.widget.data)]
        );
    }

    isChart(widget = this.props.widget) {
        return ["bar", "line", "pie"].includes(widget.widget_type);
    }

    get kpiDisplayValue() {
        const { value, format } = this.props.widget.data || {};
        if (value === null || value === undefined) {
            return "-";
        }
        if (format === "percent") {
            return formatPercentage(value);
        }
        if (format === "currency") {
            return formatFloat(value, { digits: [69, 2] });
        }
        return formatFloat(value, { digits: [69, 2] });
    }

    renderChart() {
        if (!this.canvasRef.el || typeof Chart === "undefined") {
            return;
        }
        if (this.chart) {
            this.chart.destroy();
        }
        const { widget_type, data } = this.props.widget;
        const labels = (data.labels || []).map((l) => (l === false || l === null ? "" : String(l)));
        const datasets = (data.datasets || []).map((ds, index) => {
            const color = getColor(index);
            return {
                label: ds.label,
                data: ds.data,
                backgroundColor: widget_type === "line" ? "transparent" : color,
                borderColor: color,
                fill: false,
            };
        });
        this.chart = new Chart(this.canvasRef.el, {
            type: widget_type,
            data: { labels, datasets },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: { legend: { display: widget_type === "pie" || datasets.length > 1 } },
            },
        });
    }
}
