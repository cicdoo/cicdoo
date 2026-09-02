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
        onAdded: { type: Function, optional: true },
        onSaved: { type: Function, optional: true },
        editWidgetId: { type: Number, optional: true },
        initial: { type: Object, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.title = this.props.editWidgetId ? _t("Edit Widget") : _t("Add Widget");
        const initial = this.props.initial || {};
        const config = initial.config || {};
        this.state = useState({
            queries: [],
            queryId: initial.query_id || null,
            widgetType: initial.widget_type || "table",
            columnIndex: initial.column_index || 0,
            size: initial.size || "m",
            title: initial.title || "",
            columns: [],
            previewRows: [],
            xField: config.x_field || null,
            measureKeys: config.measures ? [...config.measures] : [],
            kpiFormat: config.kpi_format || "number",
            colors: config.colors ? { ...config.colors } : {},
            tension: config.tension ?? 0,
            fill: !!config.fill,
            horizontal: !!config.horizontal,
            showLegend: config.show_legend ?? true,
            legendPosition: config.legend_position || "top",
            beginAtZero: config.begin_at_zero ?? true,
            xMeasure: config.x_measure || null,
            yMeasure: config.y_measure || null,
            rMeasure: config.r_measure || null,
            seriesField: config.series_field || null,
            gaugeMin: config.gauge_min ?? 0,
            gaugeMax: config.gauge_max ?? 100,
            gaugeUnit: config.gauge_unit || "",
            gaugeTrackColor: config.gauge_track_color || "#eaeaea",
            gaugeThresholds: config.gauge_thresholds
                ? config.gauge_thresholds.map((t) => ({ ...t }))
                : [
                      { upTo: 70, color: "#8cd610" },
                      { upTo: 90, color: "#efc600" },
                      { upTo: 100, color: "#e71831" },
                  ],
        });
        onWillStart(async () => {
            this.state.queries = await this.orm.searchRead(
                "sql.report.query",
                [],
                ["id", "name"]
            );
            if (!this.state.queryId && this.state.queries.length) {
                this.state.queryId = this.state.queries[0].id;
            }
            if (this.state.queryId) {
                await this.loadColumns(this.state.queryId);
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
            ["doughnut", _t("Doughnut Chart")],
            ["radar", _t("Radar Chart")],
            ["polarArea", _t("Polar Area Chart")],
            ["bubble", _t("Bubble Chart")],
            ["scatter", _t("Scatter Chart")],
            ["gauge", _t("Gauge Chart")],
        ];
    }

    get kpiFormats() {
        return [
            ["number", _t("Number")],
            ["currency", _t("Currency")],
            ["percent", _t("Percent")],
        ];
    }

    get columnChoices() {
        return Array.from({ length: this.props.columnCount }, (_, i) => i);
    }

    get measureColumns() {
        const measures = this.state.columns.filter((c) => c.type === "measure");
        return measures.length ? measures : this.state.columns;
    }

    get dimensionColumns() {
        const dims = this.state.columns.filter((c) => c.type !== "measure");
        return dims.length ? dims : this.state.columns;
    }

    get isChart() {
        return [
            "bar", "line", "pie", "doughnut", "radar", "polarArea", "bubble", "scatter",
        ].includes(this.state.widgetType);
    }

    get isPointChart() {
        return ["scatter", "bubble"].includes(this.state.widgetType);
    }

    get isSliceChart() {
        return ["pie", "doughnut", "polarArea"].includes(this.state.widgetType);
    }

    _distinctValueKeys(field) {
        const seen = new Set();
        const keys = [];
        for (const row of this.state.previewRows) {
            const key = String(row[field]);
            if (!seen.has(key)) {
                seen.add(key);
                keys.push({ key, label: key });
            }
        }
        return keys;
    }

    get colorableKeysAll() {
        if (this.isSliceChart) {
            return this._distinctValueKeys(this.state.xField);
        }
        if (this.isPointChart) {
            if (!this.state.seriesField) {
                return [{ key: "Series", label: _t("Series") }];
            }
            return this._distinctValueKeys(this.state.seriesField);
        }
        return this.state.measureKeys.map((key) => {
            const col = this.measureColumns.find((c) => c.key === key);
            return { key, label: col ? col.label : key };
        });
    }

    get colorableKeys() {
        return this.colorableKeysAll.slice(0, 20);
    }

    get colorableKeysOverflow() {
        return Math.max(0, this.colorableKeysAll.length - 20);
    }

    get legendPositions() {
        return [
            ["top", _t("Top")],
            ["bottom", _t("Bottom")],
            ["left", _t("Left")],
            ["right", _t("Right")],
        ];
    }

    async loadColumns(queryId) {
        try {
            const data = await this.orm.call("sql.report.query", "get_preview_data", [
                [queryId],
            ], { limit: 50 });
            this.state.columns = data.columns || [];
            this.state.previewRows = data.rows || [];
        } catch {
            this.state.columns = [];
            this.state.previewRows = [];
        }
    }

    async onChangeQuery(ev) {
        this.state.queryId = parseInt(ev.target.value, 10);
        this.state.xField = null;
        this.state.measureKeys = [];
        await this.loadColumns(this.state.queryId);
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

    onChangeTitle(ev) {
        this.state.title = ev.target.value;
    }

    onChangeXField(ev) {
        this.state.xField = ev.target.value || null;
    }

    onChangeKpiMeasure(ev) {
        this.state.measureKeys = ev.target.value ? [ev.target.value] : [];
    }

    onChangeSingleMeasure(ev) {
        this.state.measureKeys = ev.target.value ? [ev.target.value] : [];
    }

    onChangeKpiFormat(ev) {
        this.state.kpiFormat = ev.target.value;
    }

    onToggleMeasure(key, ev) {
        const checked = ev.target.checked;
        if (checked && !this.state.measureKeys.includes(key)) {
            this.state.measureKeys.push(key);
        } else if (!checked) {
            this.state.measureKeys = this.state.measureKeys.filter((k) => k !== key);
        }
    }

    onChangeColor(key, ev) {
        this.state.colors = { ...this.state.colors, [key]: ev.target.value };
    }

    onToggleFill(ev) {
        this.state.fill = ev.target.checked;
    }

    onChangeTension(ev) {
        this.state.tension = parseFloat(ev.target.value);
    }

    onToggleHorizontal(ev) {
        this.state.horizontal = ev.target.checked;
    }

    onToggleLegend(ev) {
        this.state.showLegend = ev.target.checked;
    }

    onChangeLegendPosition(ev) {
        this.state.legendPosition = ev.target.value;
    }

    onToggleBeginAtZero(ev) {
        this.state.beginAtZero = ev.target.checked;
    }

    onChangeXMeasure(ev) {
        this.state.xMeasure = ev.target.value || null;
    }

    onChangeYMeasure(ev) {
        this.state.yMeasure = ev.target.value || null;
    }

    onChangeRMeasure(ev) {
        this.state.rMeasure = ev.target.value || null;
    }

    onChangeSeriesField(ev) {
        this.state.seriesField = ev.target.value || null;
    }

    onChangeGaugeMeasure(ev) {
        this.state.measureKeys = ev.target.value ? [ev.target.value] : [];
    }

    onChangeGaugeMin(ev) {
        this.state.gaugeMin = parseFloat(ev.target.value);
    }

    onChangeGaugeMax(ev) {
        this.state.gaugeMax = parseFloat(ev.target.value);
    }

    onChangeGaugeUnit(ev) {
        this.state.gaugeUnit = ev.target.value;
    }

    onChangeGaugeTrackColor(ev) {
        this.state.gaugeTrackColor = ev.target.value;
    }

    onChangeGaugeThreshold(index, field, ev) {
        const value = field === "upTo" ? parseFloat(ev.target.value) : ev.target.value;
        this.state.gaugeThresholds = this.state.gaugeThresholds.map((t, i) =>
            i === index ? { ...t, [field]: value } : t
        );
    }

    buildConfig() {
        if (this.state.widgetType === "table") {
            return {};
        }
        if (this.state.widgetType === "kpi") {
            return {
                measures: this.state.measureKeys.slice(0, 1),
                kpi_format: this.state.kpiFormat,
            };
        }
        if (this.state.widgetType === "gauge") {
            return {
                measures: this.state.measureKeys.slice(0, 1),
                gauge_min: this.state.gaugeMin,
                gauge_max: this.state.gaugeMax,
                gauge_unit: this.state.gaugeUnit,
                gauge_track_color: this.state.gaugeTrackColor,
                gauge_thresholds: this.state.gaugeThresholds.map((t) => ({
                    upTo: t.upTo,
                    color: t.color,
                })),
            };
        }
        if (this.isPointChart) {
            const config = {
                x_measure: this.state.xMeasure,
                y_measure: this.state.yMeasure,
                series_field: this.state.seriesField,
                colors: this.state.colors,
                show_legend: this.state.showLegend,
                legend_position: this.state.legendPosition,
                begin_at_zero: this.state.beginAtZero,
            };
            if (this.state.widgetType === "bubble") {
                config.r_measure = this.state.rMeasure;
            }
            return config;
        }
        if (this.isSliceChart) {
            return {
                x_field: this.state.xField,
                measures: this.state.measureKeys.slice(0, 1),
                colors: this.state.colors,
                show_legend: this.state.showLegend,
                legend_position: this.state.legendPosition,
            };
        }
        const config = {
            x_field: this.state.xField,
            measures: this.state.measureKeys,
            colors: this.state.colors,
            show_legend: this.state.showLegend,
            legend_position: this.state.legendPosition,
        };
        if (this.state.widgetType === "line") {
            config.tension = this.state.tension;
            config.fill = this.state.fill;
        }
        if (this.state.widgetType === "bar") {
            config.horizontal = this.state.horizontal;
        }
        if (this.state.widgetType === "bar" || this.state.widgetType === "line") {
            config.begin_at_zero = this.state.beginAtZero;
        }
        return config;
    }

    async onConfirm() {
        if (!this.state.queryId) {
            return;
        }
        const vals = {
            query_id: this.state.queryId,
            widget_type: this.state.widgetType,
            column_index: this.state.columnIndex,
            size: this.state.size,
            title: this.state.title || false,
            config: this.buildConfig(),
        };
        let widgetId;
        if (this.props.editWidgetId) {
            widgetId = this.props.editWidgetId;
            await this.orm.write("sql.dashboard.widget", [widgetId], vals);
        } else {
            vals.dashboard_id = this.props.dashboardId;
            [widgetId] = await this.orm.create("sql.dashboard.widget", [vals]);
        }
        const payload = await this.orm.call("sql.dashboard.widget", "get_widget_payload", [
            [widgetId],
        ]);
        if (this.props.editWidgetId) {
            this.props.onSaved(payload);
        } else {
            this.props.onAdded(payload);
        }
        this.props.close();
    }
}
