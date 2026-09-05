/** @odoo-module **/

import { rpc } from "@web/core/network/rpc";

export { rpc };

/** Format a float-hours value (e.g. 13.5) as "13:30". */
export function formatFloatTime(value) {
    const hours = Math.floor(value || 0);
    const minutes = Math.round(((value || 0) - hours) * 60);
    return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}`;
}

/** ISO (YYYY-MM-DD) for a Date object, in local time. */
export function toIsoDate(date) {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    return `${year}-${month}-${day}`;
}

/** Monday..Friday Date objects for the week containing `date`. */
export function weekDays(date) {
    const day = date.getDay(); // 0 = Sunday
    const monday = new Date(date);
    monday.setDate(date.getDate() - ((day + 6) % 7));
    return Array.from({ length: 5 }, (_, i) => {
        const d = new Date(monday);
        d.setDate(monday.getDate() + i);
        return d;
    });
}

export const WEEKDAY_LABELS = ["Ma", "Di", "Wo", "Do", "Vr", "Za", "Zo"];
