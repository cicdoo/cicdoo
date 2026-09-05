/** @odoo-module **/

import { Component } from "@odoo/owl";

/** Colour + icon shown together everywhere a job status appears, so the
 * boards never rely on colour alone to distinguish states. */
export class BrekupaStatusBadge extends Component {
    static template = "brekupa_planner.StatusBadge";
    static props = {
        color: String,
        icon: String,
        label: String,
        size: { type: String, optional: true },
    };
    static defaultProps = { size: "md" };
}
