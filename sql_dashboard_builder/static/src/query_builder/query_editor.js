/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { Component, useEffect, useState } from "@odoo/owl";

const NUMERIC_TYPES = ["integer", "float", "monetary"];

function defaultAggForType(type) {
    return NUMERIC_TYPES.includes(type) ? "sum" : "count";
}

export class QueryEditorField extends Component {
    static template = "sql_dashboard_builder.QueryEditor";
    static props = { ...standardFieldProps };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.state = useState({
            fields: [],
            fieldFilter: "",
            dragFieldName: null,
            previewColumns: null,
            previewRows: null,
            busy: false,
        });
        useEffect(
            () => {
                this.loadFields();
            },
            () => [this.modelName]
        );
    }

    get record() {
        return this.props.record;
    }

    get queryMode() {
        return this.record.data.query_mode;
    }

    get modelName() {
        return this.record.data.model_name;
    }

    get spec() {
        return this.record.data[this.props.name] || {};
    }

    get sqlText() {
        return this.record.data.sql_text || "";
    }

    get aggregates() {
        return [
            ["sum", _t("Sum")],
            ["avg", _t("Average")],
            ["min", _t("Minimum")],
            ["max", _t("Maximum")],
            ["count", _t("Count")],
        ];
    }

    get operators() {
        return [
            ["=", "="],
            ["!=", "!="],
            [">", ">"],
            ["<", "<"],
            [">=", ">="],
            ["<=", "<="],
            ["like", _t("contains")],
            ["ilike", _t("contains (i)")],
        ];
    }

    fieldLabel(name) {
        const field = this.state.fields.find((f) => f.name === name);
        return field ? field.label : name;
    }

    get filteredFields() {
        const term = this.state.fieldFilter.trim().toLowerCase();
        if (!term) {
            return this.state.fields;
        }
        return this.state.fields.filter(
            (f) => f.label.toLowerCase().includes(term) || f.name.toLowerCase().includes(term)
        );
    }

    async loadFields() {
        this.state.fieldFilter = "";
        if (!this.modelName) {
            this.state.fields = [];
            return;
        }
        this.state.fields = await this.orm.call("sql.report.query", "get_model_fields", [
            this.modelName,
        ]);
    }

    setMode(mode) {
        this.record.update({ query_mode: mode });
    }

    updateSpec(patch) {
        this.record.update({ [this.props.name]: { ...this.spec, ...patch } });
    }

    onDragStart(field, ev) {
        ev.dataTransfer.effectAllowed = "copy";
        ev.dataTransfer.setData("text/plain", field.name);
        this.state.dragFieldName = field.name;
    }

    onDragOverZone(ev) {
        ev.preventDefault();
        ev.dataTransfer.dropEffect = "copy";
    }

    onDropZone(zoneName, ev) {
        ev.preventDefault();
        const fieldName = this.state.dragFieldName || ev.dataTransfer.getData("text/plain");
        const field = this.state.fields.find((f) => f.name === fieldName);
        if (!field) {
            return;
        }
        if (zoneName === "measures") {
            const measures = [...(this.spec.measures || [])];
            measures.push({ field: field.name, agg: defaultAggForType(field.type), label: field.label });
            this.updateSpec({ measures });
        } else if (zoneName === "filters") {
            const filters = [...(this.spec.filters || [])];
            filters.push({ field: field.name, operator: "=", value: "" });
            this.updateSpec({ filters });
        } else {
            const zone = [...(this.spec[zoneName] || [])];
            if (!zone.includes(field.name)) {
                zone.push(field.name);
            }
            this.updateSpec({ [zoneName]: zone });
        }
        this.state.dragFieldName = null;
    }

    removeFromList(zoneName, index) {
        const zone = [...(this.spec[zoneName] || [])];
        zone.splice(index, 1);
        this.updateSpec({ [zoneName]: zone });
    }

    updateMeasure(index, patch) {
        const measures = (this.spec.measures || []).map((m, i) =>
            i === index ? { ...m, ...patch } : m
        );
        this.updateSpec({ measures });
    }

    updateFilter(index, patch) {
        const filters = (this.spec.filters || []).map((f, i) =>
            i === index ? { ...f, ...patch } : f
        );
        this.updateSpec({ filters });
    }

    onChangeSqlText(ev) {
        this.record.update({ sql_text: ev.target.value });
    }

    async onValidate() {
        this.state.busy = true;
        try {
            await this.record.save();
            if (!this.record.resId) {
                return;
            }
            await this.orm.call("sql.report.query", "action_validate", [[this.record.resId]]);
            this.notification.add(_t("The query is valid."), { type: "success" });
        } finally {
            this.state.busy = false;
        }
    }

    async onPreview() {
        this.state.busy = true;
        try {
            await this.record.save();
            if (!this.record.resId) {
                return;
            }
            const data = await this.orm.call("sql.report.query", "get_preview_data", [
                [this.record.resId],
            ]);
            this.state.previewColumns = data.columns;
            this.state.previewRows = data.rows;
        } finally {
            this.state.busy = false;
        }
    }
}

registry.category("fields").add("sql_query_builder", {
    component: QueryEditorField,
    supportedTypes: ["json"],
});
