/** @odoo-module */

import { registry } from "@web/core/registry";

/**
 * Subscribes to the "queue_action_notification" bus channel.
 *
 * Payload shape:
 *   { title, message, type, sticky, links: [{ name, url }, ...] }
 *
 * Each link is turned into a notification button whose onClick opens the
 * download URL — this cannot be done via the standard "simple_notification"
 * channel because onClick functions cannot be serialised over the bus wire.
 */
export const queueNotificationService = {
    dependencies: ["bus_service", "notification"],
    start(_env, { bus_service, notification }) {
        bus_service.subscribe(
            "queue_action_notification",
            ({ title, message, type, sticky, links }) => {
                const buttons = (links || []).map((link) => ({
                    name: link.name,
                    primary: true,
                    onClick: () => window.open(link.url, "_blank"),
                }));
                notification.add(message, { title, type, sticky, buttons });
            }
        );
    },
};

registry
    .category("services")
    .add("queue_action_notification", queueNotificationService);
