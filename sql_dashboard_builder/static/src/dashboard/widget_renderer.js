/** @odoo-module **/

import { loadBundle } from "@web/core/assets";
import { getColor } from "@web/core/colors/colors";
import { formatFloat } from "@web/core/utils/numbers";
import { Component, onWillStart, onWillUpdateProps, useEffect, useRef, useState } from "@odoo/owl";

const CHARTJS_TYPES = ["bar", "line", "pie"];
const D3_TYPES = ["d3_bar", "d3_treemap", "d3_line", "d3_donut", "d3_hbar"];
const CSV_FORMULA_PREFIXES = ["=", "+", "-", "@"];

function formatPercentage(value) {
    return `${formatFloat((value || 0) * 100, { trailingZeros: false, thousandsSep: "" })}%`;
}

export class SqlDashboardWidgetRenderer extends Component {
    static template = "sql_dashboard_builder.WidgetRenderer";
    static props = {
        widget: Object,
    };

    setup() {
        this.canvasRef = useRef("canvas");
        this.d3Ref = useRef("d3container");
        this.chart = null;
        this.tableState = useState({ page: 1, pageSize: 25 });
        onWillStart(() => {
            const proms = [];
            if (this.isChart()) {
                proms.push(loadBundle("web.chartjs_lib"));
            }
            if (this.isD3()) {
                proms.push(loadBundle("sql_dashboard_builder.d3_lib"));
            }
            return Promise.all(proms);
        });
        onWillUpdateProps((nextProps) => {
            const proms = [];
            if (this.isChart(nextProps.widget)) {
                proms.push(loadBundle("web.chartjs_lib"));
            }
            if (this.isD3(nextProps.widget)) {
                proms.push(loadBundle("sql_dashboard_builder.d3_lib"));
            }
            return Promise.all(proms);
        });
        useEffect(
            () => {
                if (this.isChart()) {
                    this.renderChart();
                } else if (this.isD3()) {
                    this.renderD3();
                } else if (this.props.widget.widget_type === "table") {
                    this.tableState.page = 1;
                }
                return () => this.chart && this.chart.destroy();
            },
            () => [
                this.canvasRef.el,
                this.d3Ref.el,
                this.props.widget.widget_type,
                JSON.stringify(this.props.widget.data),
            ]
        );
    }

    isChart(widget = this.props.widget) {
        return CHARTJS_TYPES.includes(widget.widget_type);
    }

    isD3(widget = this.props.widget) {
        return D3_TYPES.includes(widget.widget_type);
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

    renderD3() {
        const el = this.d3Ref.el;
        if (!el || typeof d3 === "undefined") {
            return;
        }
        d3.select(el).selectAll("*").remove();
        const { widget_type, data } = this.props.widget;
        const labels = data.labels || [];
        const datasets = data.datasets || [];
        if (!labels.length || !datasets.length) {
            d3.select(el)
                .append("div")
                .attr("class", "text-muted text-center pt-4")
                .text("No data");
            return;
        }
        if (widget_type === "d3_bar") {
            this.renderD3Bar(el, { labels, datasets });
        } else if (widget_type === "d3_treemap") {
            this.renderD3Treemap(el, { labels, datasets });
        } else if (widget_type === "d3_hbar") {
            this.renderD3HBar(el, { labels, datasets });
        } else if (widget_type === "d3_line") {
            this.renderD3Line(el, { labels, datasets });
        } else if (widget_type === "d3_donut") {
            this.renderD3Donut(el, { labels, datasets });
        }
    }

    renderD3Bar(el, { labels, datasets }) {
        const width = el.clientWidth || 300;
        const height = el.clientHeight || 220;
        const margin = { top: 10, right: 10, bottom: 30, left: 40 };
        const strLabels = labels.map((l) => (l === false || l === null ? "" : String(l)));

        const svg = d3.select(el).append("svg")
            .attr("viewBox", `0 0 ${width} ${height}`)
            .attr("preserveAspectRatio", "xMidYMid meet");

        const x0 = d3.scaleBand()
            .domain(strLabels)
            .range([margin.left, width - margin.right])
            .paddingInner(0.2);
        const x1 = d3.scaleBand()
            .domain(datasets.map((ds, i) => i))
            .range([0, x0.bandwidth()])
            .padding(0.05);
        const maxValue = d3.max(datasets.flatMap((ds) => ds.data.map((v) => v || 0))) || 0;
        const y = d3.scaleLinear()
            .domain([0, maxValue]).nice()
            .range([height - margin.bottom, margin.top]);

        svg.append("g")
            .attr("transform", `translate(0, ${height - margin.bottom})`)
            .call(d3.axisBottom(x0).tickSizeOuter(0))
            .selectAll("text")
            .style("font-size", "10px");
        svg.append("g")
            .attr("transform", `translate(${margin.left}, 0)`)
            .call(d3.axisLeft(y).ticks(5));

        const groups = svg.selectAll(".o_sql_d3_bar_group")
            .data(strLabels)
            .join("g")
            .attr("class", "o_sql_d3_bar_group")
            .attr("transform", (label) => `translate(${x0(label)}, 0)`);

        datasets.forEach((ds, dsIndex) => {
            const color = getColor(dsIndex);
            groups.append("rect")
                .attr("x", () => x1(dsIndex))
                .attr("y", (label, i) => y(ds.data[i] || 0))
                .attr("width", x1.bandwidth())
                .attr("height", (label, i) => y(0) - y(ds.data[i] || 0))
                .attr("fill", color)
                .append("title")
                .text((label, i) => `${ds.label}: ${ds.data[i]}`);
        });
    }

    renderD3Treemap(el, { labels, datasets }) {
        const width = el.clientWidth || 300;
        const height = el.clientHeight || 220;
        const values = datasets[0].data;
        const leaves = labels
            .map((label, i) => ({
                name: label === false || label === null ? "" : String(label),
                value: values[i] || 0,
            }))
            .filter((leaf) => leaf.value > 0);

        if (!leaves.length) {
            d3.select(el)
                .append("div")
                .attr("class", "text-muted text-center pt-4")
                .text("No data");
            return;
        }

        const root = d3.hierarchy({ children: leaves }).sum((d) => d.value);
        d3.treemap().size([width, height]).paddingInner(2)(root);

        const svg = d3.select(el).append("svg")
            .attr("viewBox", `0 0 ${width} ${height}`)
            .attr("preserveAspectRatio", "xMidYMid meet");

        const nodes = svg.selectAll(".o_sql_d3_treemap_leaf")
            .data(root.leaves())
            .join("g")
            .attr("class", "o_sql_d3_treemap_leaf")
            .attr("transform", (d) => `translate(${d.x0}, ${d.y0})`);

        nodes.append("rect")
            .attr("width", (d) => Math.max(0, d.x1 - d.x0))
            .attr("height", (d) => Math.max(0, d.y1 - d.y0))
            .attr("fill", (d, i) => getColor(i))
            .append("title")
            .text((d) => `${d.data.name}: ${d.data.value}`);

        nodes
            .filter((d) => d.x1 - d.x0 > 40 && d.y1 - d.y0 > 20)
            .append("text")
            .attr("x", 4)
            .attr("y", 14)
            .attr("fill", "#fff")
            .style("font-size", "11px")
            .text((d) => d.data.name);
    }

    renderD3HBar(el, { labels, datasets }) {
        const width = el.clientWidth || 300;
        const height = el.clientHeight || 220;
        const margin = { top: 10, right: 20, bottom: 30, left: 90 };
        const strLabels = labels.map((l) => (l === false || l === null ? "" : String(l)));

        const svg = d3.select(el).append("svg")
            .attr("viewBox", `0 0 ${width} ${height}`)
            .attr("preserveAspectRatio", "xMidYMid meet");

        const y0 = d3.scaleBand()
            .domain(strLabels)
            .range([margin.top, height - margin.bottom])
            .paddingInner(0.2);
        const y1 = d3.scaleBand()
            .domain(datasets.map((ds, i) => i))
            .range([0, y0.bandwidth()])
            .padding(0.05);
        const maxValue = d3.max(datasets.flatMap((ds) => ds.data.map((v) => v || 0))) || 0;
        const x = d3.scaleLinear()
            .domain([0, maxValue]).nice()
            .range([margin.left, width - margin.right]);

        svg.append("g")
            .attr("transform", `translate(0, ${margin.top})`)
            .call(d3.axisLeft(y0).tickSizeOuter(0))
            .selectAll("text")
            .style("font-size", "10px");
        svg.append("g")
            .attr("transform", `translate(0, ${height - margin.bottom})`)
            .call(d3.axisBottom(x).ticks(5));

        const groups = svg.selectAll(".o_sql_d3_hbar_group")
            .data(strLabels)
            .join("g")
            .attr("class", "o_sql_d3_hbar_group")
            .attr("transform", (label) => `translate(0, ${y0(label)})`);

        datasets.forEach((ds, dsIndex) => {
            const color = getColor(dsIndex);
            groups.append("rect")
                .attr("x", () => x(0))
                .attr("y", () => y1(dsIndex))
                .attr("width", (label, i) => x(ds.data[i] || 0) - x(0))
                .attr("height", y1.bandwidth())
                .attr("fill", color)
                .append("title")
                .text((label, i) => `${ds.label}: ${ds.data[i]}`);
        });
    }

    renderD3Line(el, { labels, datasets }) {
        const width = el.clientWidth || 300;
        const height = el.clientHeight || 220;
        const margin = { top: 10, right: 10, bottom: 30, left: 40 };
        const strLabels = labels.map((l) => (l === false || l === null ? "" : String(l)));

        const svg = d3.select(el).append("svg")
            .attr("viewBox", `0 0 ${width} ${height}`)
            .attr("preserveAspectRatio", "xMidYMid meet");

        const x = d3.scalePoint()
            .domain(strLabels)
            .range([margin.left, width - margin.right])
            .padding(0.5);
        const maxValue = d3.max(datasets.flatMap((ds) => ds.data.map((v) => v || 0))) || 0;
        const y = d3.scaleLinear()
            .domain([0, maxValue]).nice()
            .range([height - margin.bottom, margin.top]);

        svg.append("g")
            .attr("transform", `translate(0, ${height - margin.bottom})`)
            .call(d3.axisBottom(x).tickSizeOuter(0))
            .selectAll("text")
            .style("font-size", "10px");
        svg.append("g")
            .attr("transform", `translate(${margin.left}, 0)`)
            .call(d3.axisLeft(y).ticks(5));

        datasets.forEach((ds, dsIndex) => {
            const color = getColor(dsIndex);
            const line = d3.line()
                .x((d, i) => x(strLabels[i]))
                .y((d) => y(d || 0));
            svg.append("path")
                .datum(ds.data)
                .attr("fill", "none")
                .attr("stroke", color)
                .attr("stroke-width", 2)
                .attr("d", line);
            svg.selectAll(`.o_sql_d3_line_point_${dsIndex}`)
                .data(ds.data)
                .join("circle")
                .attr("class", `o_sql_d3_line_point_${dsIndex}`)
                .attr("cx", (d, i) => x(strLabels[i]))
                .attr("cy", (d) => y(d || 0))
                .attr("r", 3)
                .attr("fill", color)
                .append("title")
                .text((d, i) => `${ds.label} (${strLabels[i]}): ${d}`);
        });
    }

    renderD3Donut(el, { labels, datasets }) {
        const width = el.clientWidth || 300;
        const height = el.clientHeight || 220;
        const values = datasets[0].data;
        const slices = labels
            .map((label, i) => ({
                name: label === false || label === null ? "" : String(label),
                value: values[i] || 0,
            }))
            .filter((slice) => slice.value > 0);

        if (!slices.length) {
            d3.select(el)
                .append("div")
                .attr("class", "text-muted text-center pt-4")
                .text("No data");
            return;
        }

        const radius = Math.min(width, height) / 2 - 10;
        const svg = d3.select(el).append("svg")
            .attr("viewBox", `0 0 ${width} ${height}`)
            .attr("preserveAspectRatio", "xMidYMid meet")
            .append("g")
            .attr("transform", `translate(${width / 2}, ${height / 2})`);

        const pie = d3.pie().value((d) => d.value).sort(null);
        const arc = d3.arc().innerRadius(radius * 0.55).outerRadius(radius);

        svg.selectAll(".o_sql_d3_donut_slice")
            .data(pie(slices))
            .join("path")
            .attr("class", "o_sql_d3_donut_slice")
            .attr("d", arc)
            .attr("fill", (d, i) => getColor(i))
            .append("title")
            .text((d) => `${d.data.name}: ${d.data.value}`);
    }
}
