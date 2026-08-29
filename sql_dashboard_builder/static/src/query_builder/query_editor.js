/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useDebounced } from "@web/core/utils/timing";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { AutoComplete } from "@web/core/autocomplete/autocomplete";
import { Component, useEffect, useRef, useState } from "@odoo/owl";

const NUMERIC_TYPES = ["integer", "float", "monetary"];

const SQL_KEYWORDS = [
    "SELECT", "FROM", "WHERE", "JOIN", "LEFT JOIN", "INNER JOIN", "ON",
    "GROUP BY", "ORDER BY", "HAVING", "LIMIT", "OFFSET", "AS", "AND", "OR",
    "NOT", "IN", "LIKE", "ILIKE", "IS NULL", "IS NOT NULL", "DISTINCT",
    "UNION", "UNION ALL", "WITH", "CASE", "WHEN", "THEN", "ELSE", "END",
    "BETWEEN", "COALESCE", "COUNT", "SUM", "AVG", "MIN", "MAX",
];

const SUGGESTION_LIMIT = 15;
const VALIDATE_DEBOUNCE_MS = 400;
const TOKEN_RE = /[A-Za-z0-9_.]/;

function defaultAggForType(type) {
    return NUMERIC_TYPES.includes(type) ? "sum" : "count";
}

/**
 * Mirrors the textarea's text into a hidden div with identical font metrics
 * to measure the pixel position of a caret index (no external dependency).
 */
function getCaretCoordinates(textarea, position) {
    const div = document.createElement("div");
    const style = window.getComputedStyle(textarea);
    const props = [
        "boxSizing", "width", "fontFamily", "fontSize", "fontWeight", "letterSpacing",
        "lineHeight", "paddingTop", "paddingRight", "paddingBottom", "paddingLeft",
        "borderTopWidth", "borderRightWidth", "borderBottomWidth", "borderLeftWidth",
        "whiteSpace", "wordWrap",
    ];
    for (const prop of props) {
        div.style[prop] = style[prop];
    }
    div.style.position = "absolute";
    div.style.visibility = "hidden";
    div.style.whiteSpace = "pre-wrap";
    div.style.wordWrap = "break-word";
    div.style.top = "0";
    div.style.left = "-9999px";

    div.textContent = textarea.value.substring(0, position);
    const span = document.createElement("span");
    span.textContent = textarea.value.substring(position) || ".";
    div.appendChild(span);
    document.body.appendChild(div);

    const top = span.offsetTop - textarea.scrollTop + parseInt(style.lineHeight || "20", 10);
    const left = span.offsetLeft - textarea.scrollLeft;
    document.body.removeChild(div);
    return { top, left };
}

export class QueryEditorField extends Component {
    static template = "sql_dashboard_builder.QueryEditor";
    static props = { ...standardFieldProps };
    static components = { AutoComplete };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.sqlTextareaRef = useRef("sqlTextarea");
        this.validateRequestId = 0;
        this.state = useState({
            fields: [],
            fieldFilter: "",
            dragFieldName: null,
            previewColumns: null,
            previewRows: null,
            busy: false,
            schemaTables: null,
            schemaLoading: false,
            suggestions: [],
            suggestionIndex: 0,
            suggestionPos: { top: 0, left: 0 },
            sqlValidation: { status: "idle", message: "" },
        });
        this.debouncedValidate = useDebounced(this.runValidation.bind(this), VALIDATE_DEBOUNCE_MS);
        useEffect(
            () => {
                this.loadFields();
            },
            () => [this.modelName]
        );
        useEffect(
            () => {
                if (this.queryMode === "sql" && !this.state.schemaTables && !this.state.schemaLoading) {
                    this.loadSchemaInfo();
                }
            },
            () => [this.queryMode]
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
        if (field) {
            this.addField(zoneName, field);
        }
        this.state.dragFieldName = null;
    }

    addField(zoneName, field) {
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
    }

    get fieldSources() {
        return [{ options: (request) => this.searchFieldOptions(request) }];
    }

    searchFieldOptions(request) {
        const term = (request || "").trim().toLowerCase();
        const fields = term
            ? this.state.fields.filter(
                  (f) => f.label.toLowerCase().includes(term) || f.name.toLowerCase().includes(term)
              )
            : this.state.fields;
        return fields.map((f) => ({ label: f.label, fieldName: f.name }));
    }

    onZoneFieldSelect(zoneName, option) {
        const field = this.state.fields.find((f) => f.name === option.fieldName);
        if (field) {
            this.addField(zoneName, field);
        }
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

    async loadSchemaInfo() {
        this.state.schemaLoading = true;
        try {
            this.state.schemaTables = await this.orm.call(
                "sql.report.query",
                "get_sql_schema_info",
                []
            );
        } finally {
            this.state.schemaLoading = false;
        }
    }

    /** Scans left from `position` for the identifier currently being typed. */
    currentToken(text, position) {
        let start = position;
        while (start > 0 && TOKEN_RE.test(text[start - 1])) {
            start--;
        }
        return { token: text.substring(start, position), start };
    }

    computeSuggestions(token) {
        if (!token || token.length < 2 || !this.state.schemaTables) {
            return [];
        }
        const term = token.toLowerCase();
        const lastDot = term.lastIndexOf(".");
        if (lastDot !== -1) {
            const tableTerm = term.substring(0, lastDot);
            const colTerm = term.substring(lastDot + 1);
            const table = this.state.schemaTables.find((t) => t.table === tableTerm);
            if (!table) {
                return [];
            }
            return table.columns
                .filter((c) => c.toLowerCase().startsWith(colTerm))
                .slice(0, SUGGESTION_LIMIT)
                .map((c) => tableTerm + "." + c);
        }
        const candidates = [
            ...SQL_KEYWORDS,
            ...this.state.schemaTables.map((t) => t.table),
        ];
        const seen = new Set();
        const matches = [];
        for (const candidate of candidates) {
            if (candidate.toLowerCase().startsWith(term) && !seen.has(candidate)) {
                seen.add(candidate);
                matches.push(candidate);
                if (matches.length >= SUGGESTION_LIMIT) {
                    break;
                }
            }
        }
        return matches;
    }

    onSqlInput(ev) {
        const textarea = ev.target;
        this.record.update({ sql_text: textarea.value });

        const { token } = this.currentToken(textarea.value, textarea.selectionStart);
        this.state.suggestions = this.computeSuggestions(token);
        this.state.suggestionIndex = 0;
        if (this.state.suggestions.length) {
            this.state.suggestionPos = getCaretCoordinates(textarea, textarea.selectionStart);
        }

        this.debouncedValidate();
    }

    onSqlKeydown(ev) {
        if (!this.state.suggestions.length) {
            return;
        }
        if (ev.key === "ArrowDown") {
            ev.preventDefault();
            this.state.suggestionIndex = (this.state.suggestionIndex + 1) % this.state.suggestions.length;
        } else if (ev.key === "ArrowUp") {
            ev.preventDefault();
            this.state.suggestionIndex =
                (this.state.suggestionIndex - 1 + this.state.suggestions.length) %
                this.state.suggestions.length;
        } else if (ev.key === "Enter" || ev.key === "Tab") {
            ev.preventDefault();
            this.applySuggestion(this.state.suggestions[this.state.suggestionIndex]);
        } else if (ev.key === "Escape") {
            this.state.suggestions = [];
        }
    }

    onSqlBlur() {
        // Delay so a mousedown on a suggestion registers before the list closes.
        setTimeout(() => {
            this.state.suggestions = [];
        }, 150);
    }

    applySuggestion(item) {
        const textarea = this.sqlTextareaRef.el;
        if (!textarea) {
            return;
        }
        const text = textarea.value;
        const { token, start } = this.currentToken(text, textarea.selectionStart);
        const end = start + token.length;
        const newText = text.substring(0, start) + item + text.substring(end);
        this.record.update({ sql_text: newText });
        this.state.suggestions = [];

        const newPos = start + item.length;
        // Wait for the field's re-render before repositioning the caret.
        setTimeout(() => {
            textarea.focus();
            textarea.setSelectionRange(newPos, newPos);
        });
    }

    async runValidation() {
        const text = this.sqlText.trim();
        if (!text) {
            this.state.sqlValidation = { status: "idle", message: "" };
            return;
        }
        const requestId = ++this.validateRequestId;
        this.state.sqlValidation = { status: "checking", message: "" };
        try {
            await this.orm.call("sql.report.query", "validate_sql_text", [text]);
            if (requestId === this.validateRequestId) {
                this.state.sqlValidation = { status: "valid", message: "" };
            }
        } catch (error) {
            if (requestId === this.validateRequestId) {
                const message = error.data?.message || _t("Invalid SQL query.");
                this.state.sqlValidation = { status: "invalid", message };
            }
        }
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
