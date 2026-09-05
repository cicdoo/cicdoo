/** @odoo-module **/

import { Component, mount, onWillStart, useState } from "@odoo/owl";
import { getTemplate } from "@web/core/templates";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { rpc } from "../common/api";

export class WarehouseBoard extends Component {
    static template = "brekupa_planner.WarehouseBoard";
    static props = {};

    setup() {
        this.state = useState({
            jobs: [],
            publishedAt: null,
            loading: true,
            error: null,
        });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        try {
            const data = await rpc("/brekupa/warehouse/data");
            this.state.jobs = data.jobs;
            this.state.publishedAt = data.published_at;
            this.state.error = null;
        } catch (e) {
            this.state.error = _t("Unable to load the pick list.");
        } finally {
            this.state.loading = false;
        }
    }

    async togglePicked(line) {
        line.picked = !line.picked;
        await rpc("/brekupa/warehouse/pick", { line_id: line.id, picked: line.picked });
    }
}

registry.category("services").add("brekupa_planner.warehouse_board", {
    start(env) {
        const target = document.getElementById("brekupa_warehouse_root");
        if (!target) {
            return;
        }
        const props = JSON.parse(target.dataset.props || "{}");
        mount(WarehouseBoard, target, { env, props, getTemplate, dev: env.debug });
    },
});
