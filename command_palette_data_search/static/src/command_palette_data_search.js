import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { DefaultCommandItem } from "@web/core/commands/command_palette";

export const MIN_TERM_LENGTH = 2;

registry.category("command_categories").add("data_search", { namespace: "#" }, { sequence: 20 });

registry.category("command_setup").add("#", {
    name: _t("Search records"),
    debounceDelay: 300,
    placeholder: _t("Search records..."),
    emptyMessage: _t("No record found"),
});

registry.category("command_provider").add("data_search", {
    namespace: "#",
    async provide(env, options) {
        const term = (options.searchValue || "").trim();
        if (term.length < MIN_TERM_LENGTH) {
            return [];
        }
        const records = await env.services.orm.call(
            "command.palette.search.model",
            "search_data",
            [term]
        );
        return records.map((rec) => ({
            Component: DefaultCommandItem,
            category: "data_search",
            name: `${rec.model_label}: ${rec.display_name}`,
            action: () =>
                env.services.action.doAction({
                    type: "ir.actions.act_window",
                    res_model: rec.model,
                    res_id: rec.id,
                    views: [[false, "form"]],
                    target: "current",
                }),
        }));
    },
});
