import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("command_palette_data_search_searchbar_tour", {
    steps: () => [
        {
            trigger: ".o_searchview_input",
            run: "edit #Zqxv",
        },
        {
            trigger: ".o_command_palette_search .o_namespace:contains('#')",
        },
        {
            trigger: ".o_command_palette",
            run() {
                if (document.querySelector(".o_searchview_facet")) {
                    throw new Error("No facet should be created for # search");
                }
            },
        },
        {
            trigger: ".o_command_palette_search input",
            run: "press Escape",
        },
        {
            trigger: ".o_searchview_input",
            run: "edit abc && press Enter",
        },
        {
            trigger: ".o_searchview_facet",
        },
    ],
});
