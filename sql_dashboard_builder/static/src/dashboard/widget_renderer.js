/** @odoo-module **/

import { loadBundle } from "@web/core/assets";
import { getColor } from "@web/core/colors/colors";
import { formatFloat } from "@web/core/utils/numbers";
import { Component, onWillStart, onWillUpdateProps, useEffect, useRef, useState } from "@odoo/owl";

const CHARTJS_TYPES = ["bar", "line", "pie", "doughnut", "radar", "polarArea", "bubble", "scatter", "gauge"];
const RADIAL_TYPES = ["pie", "doughnut", "polarArea", "radar"];
const SCALED_TYPES = ["bar", "line", "scatter", "bubble"];
const SLICE_TYPES = ["pie", "doughnut", "polarArea"];
const CSV_FORMULA_PREFIXES = ["=", "+", "-", "@"];

function formatPercentage(value) {
    return `${formatFloat((value || 0) * 100, { trailingZeros: false, thousandsSep: "" })}%`;
}

let gaugePluginRegistered = false;
function ensureGaugePlugin() {
    if (gaugePluginRegistered) {
        return;
    }
    Chart.register({
        id: "gaugeCenterLabel",
        beforeDraw(chart) {
            const opts = chart.config.options.plugins.gaugeCenterLabel;
            if (!opts) {
                return;
            }
            const { ctx, chartArea } = chart;
            const x = (chartArea.left + chartArea.right) / 2;
            const y = chartArea.bottom - (chartArea.bottom - chartArea.top) * 0.1;
            ctx.save();
            ctx.textAlign = "center";
            ctx.fillStyle = opts.valueColor;
            ctx.font = "bold 28px sans-serif";
            ctx.fillText(opts.valueText, x, y);
            ctx.fillStyle = opts.labelColor;
            ctx.font = "12px sans-serif";
            ctx.fillText(opts.labelText, x, y + 18);
            ctx.restore();
        },
    });
    gaugePluginRegistered = true;
}

export class SqlDashboardWidgetRenderer extends Component {
    static template = "sql_dashboard_builder.WidgetRenderer";
    static props = {
        widget: Object,
    };

    setup() {
        this.canvasRef = useRef("canvas");
        this.chart = null;
        this.tableState = useState({ page: 1, pageSize: 25 });
        onWillStart(() => {
            if (this.isChart()) {
                return loadBundle("web.chartjs_lib");
            }
        });
        onWillUpdateProps((nextProps) => {
            if (this.isChart(nextProps.widget)) {
                return loadBundle("web.chartjs_lib");
            }
        });
        useEffect(
            () => {
                if (this.isChart()) {
                    this.renderChart();
                } else if (this.props.widget.widget_type === "table") {
                    this.tableState.page = 1;
                }
                return () => this.chart && this.chart.destroy();
            },
            () => [
                this.canvasRef.el,
                this.props.widget.widget_type,
                JSON.stringify(this.props.widget.data),
                JSON.stringify(this.props.widget.config),
            ]
        );
    }

    isChart(widget = this.props.widget) {
        return CHARTJS_TYPES.includes(widget.widget_type);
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

    get tableRows() {
        return (this.props.widget.data && this.props.widget.data.rows) || [];
    }

    get pageCount() {
        return Math.max(1, Math.ceil(this.tableRows.length / this.tableState.pageSize));
    }

    get pagedRows() {
        const start = (this.tableState.page - 1) * this.tableState.pageSize;
        return this.tableRows.slice(start, start + this.tableState.pageSize);
    }

    setPage(page) {
        this.tableState.page = Math.min(Math.max(page, 1), this.pageCount);
    }

    changePageSize(ev) {
        this.tableState.pageSize = parseInt(ev.target.value, 10);
        this.tableState.page = 1;
    }

    _csvCell(value) {
        let text = value === null || value === undefined || value === false ? "" : String(value);
        if (CSV_FORMULA_PREFIXES.includes(text[0])) {
            text = "'" + text;
        }
        if (/[",\n]/.test(text)) {
            text = '"' + text.replace(/"/g, '""') + '"';
        }
        return text;
    }

    exportCsv() {
        const columns = (this.props.widget.data && this.props.widget.data.columns) || [];
        const rows = this.tableRows;
        const lines = [columns.map((col) => this._csvCell(col.label)).join(",")];
        for (const row of rows) {
            lines.push(columns.map((col) => this._csvCell(row[col.key])).join(","));
        }
        const csv = lines.join("\r\n");
        const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${this.props.widget.title || "table"}.csv`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
    }

    printTable() {
        const columns = (this.props.widget.data && this.props.widget.data.columns) || [];
        const rows = this.tableRows;
        const escapeHtml = (value) => {
            const text = value === null || value === undefined || value === false ? "" : String(value);
            return text
                .replace(/&/g, "&amp;")
                .replace(/</g, "&lt;")
                .replace(/>/g, "&gt;");
        };
        const headerHtml = columns.map((col) => `<th>${escapeHtml(col.label)}</th>`).join("");
        const rowsHtml = rows
            .map(
                (row) =>
                    `<tr>${columns.map((col) => `<td>${escapeHtml(row[col.key])}</td>`).join("")}</tr>`
            )
            .join("");
        const win = window.open("", "_blank");
        if (!win) {
            return;
        }
        win.document.write(`<!DOCTYPE html>
<html>
<head>
<title>${escapeHtml(this.props.widget.title)}</title>
<style>
    body { font-family: sans-serif; padding: 16px; }
    table { border-collapse: collapse; width: 100%; }
    th, td { border: 1px solid #ccc; padding: 4px 8px; text-align: left; font-size: 12px; }
    th { background: #f5f5f5; }
</style>
</head>
<body>
<h3>${escapeHtml(this.props.widget.title)}</h3>
<table><thead><tr>${headerHtml}</tr></thead><tbody>${rowsHtml}</tbody></table>
</body>
</html>`);
        win.document.close();
        win.onload = () => win.print();
    }

    renderChart() {
        if (!this.canvasRef.el || typeof Chart === "undefined") {
            return;
        }
        if (this.chart) {
            this.chart.destroy();
        }
        const { widget_type, data } = this.props.widget;
        const config = this.props.widget.config || {};
        const colors = config.colors || {};

        if (widget_type === "scatter" || widget_type === "bubble") {
            const datasets = (data.datasets || []).map((ds, index) => {
                const color = colors[String(ds.label)] ?? getColor(index);
                return {
                    label: ds.label,
                    data: ds.data,
                    backgroundColor: color,
                    borderColor: color,
                    showLine: false,
                };
            });
            this.chart = new Chart(this.canvasRef.el, {
                type: widget_type,
                data: { datasets },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            display: config.showLegend ?? datasets.length > 1,
                            position: config.legendPosition || "top",
                        },
                    },
                    scales: { y: { beginAtZero: config.beginAtZero ?? true } },
                },
            });
            return;
        }

        if (widget_type === "gauge") {
            ensureGaugePlugin();
            const min = config.gauge_min ?? 0;
            const max = config.gauge_max ?? 100;
            const value = Math.min(Math.max(data.value ?? min, min), max);
            const thresholds = config.gauge_thresholds || [
                { upTo: 70, color: "rgb(140, 214, 16)" },
                { upTo: 90, color: "rgb(239, 198, 0)" },
                { upTo: max, color: "rgb(231, 24, 49)" },
            ];
            const pct = max > min ? ((value - min) / (max - min)) * 100 : 0;
            const band = thresholds.find((t) => pct <= t.upTo) || thresholds[thresholds.length - 1];
            const unit = config.gauge_unit ?? "";
            this.chart = new Chart(this.canvasRef.el, {
                type: "doughnut",
                data: {
                    datasets: [{
                        data: [value - min, max - value],
                        backgroundColor: [band.color, config.gauge_track_color || "rgb(234, 234, 234)"],
                        borderWidth: 0,
                    }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    aspectRatio: 2,
                    circumference: 180,
                    rotation: -90,
                    cutout: "70%",
                    plugins: {
                        legend: { display: false },
                        gaugeCenterLabel: {
                            valueText: `${formatFloat(value, { digits: [69, 2] })}${unit}`,
                            labelText: data.label || "",
                            valueColor: band.color,
                            labelColor: "#888",
                        },
                    },
                },
            });
            return;
        }

        const labels = (data.labels || []).map((l) => (l === false || l === null ? "" : String(l)));

        if (SLICE_TYPES.includes(widget_type)) {
            const ds = (data.datasets || [])[0] || { data: [] };
            const dataset = {
                label: ds.label,
                data: ds.data,
                backgroundColor: labels.map((l, i) => colors[l] ?? getColor(i)),
                borderColor: "#ffffff",
            };
            this.chart = new Chart(this.canvasRef.el, {
                type: widget_type,
                data: { labels, datasets: [dataset] },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: {
                            display: config.showLegend ?? true,
                            position: config.legendPosition || "top",
                        },
                    },
                },
            });
            return;
        }

        const datasets = (data.datasets || []).map((ds, index) => {
            const color = colors[String(ds.key)] ?? getColor(index);
            const dataset = {
                label: ds.label,
                data: ds.data,
                backgroundColor: widget_type === "line" ? "transparent" : color,
                borderColor: color,
            };
            if (widget_type === "line") {
                dataset.tension = config.tension ?? 0;
                dataset.fill = !!config.fill;
            }
            return dataset;
        });

        const options = {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    display: config.showLegend ?? (RADIAL_TYPES.includes(widget_type) || datasets.length > 1),
                    position: config.legendPosition || "top",
                },
            },
        };
        if (widget_type === "bar") {
            options.indexAxis = config.horizontal ? "y" : "x";
        }
        if (SCALED_TYPES.includes(widget_type)) {
            options.scales = { y: { beginAtZero: config.beginAtZero ?? true } };
        }

        this.chart = new Chart(this.canvasRef.el, {
            type: widget_type,
            data: { labels, datasets },
            options,
        });
    }
}
