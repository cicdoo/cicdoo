odoo.define('button_action_queue.queue_notification_service', function (require) {
    'use strict';

    var AbstractService = require('web.AbstractService');
    var core = require('web.core');

    var QueueNotificationService = AbstractService.extend({
        name: 'queue_notification_service',
        dependencies: ['bus_service'],

        start: function () {
            this._super.apply(this, arguments);
            this.call('bus_service', 'onNotification', this, this._onNotification.bind(this));
        },

        _onNotification: function (notifications) {
            var self = this;
            notifications.forEach(function (notification) {
                if (notification.type === 'queue_action_notification') {
                    self._handleQueueNotification(notification.payload);
                }
            });
        },

        _handleQueueNotification: function (payload) {
            var title = payload.title;
            var message = payload.message;
            var type = payload.type || 'success';
            var sticky = payload.sticky !== undefined ? payload.sticky : true;
            var links = payload.links || [];

            var buttons = links.map(function (link) {
                return {
                    text: link.name,
                    primary: true,
                    click: link.reload
                        ? function () { window.location.reload(); }
                        : function () { window.open(link.url, '_blank'); },
                };
            });

            // this.env.services.notification is the legacy→OWL bridge
            // (set up by makeLegacyNotificationService in legacy_setup.js)
            this.env.services.notification.notify({
                title: title,
                message: message,
                type: type,
                sticky: sticky,
                buttons: buttons,
            });
        },
    });

    core.serviceRegistry.add('queue_notification_service', QueueNotificationService);

    return QueueNotificationService;
});
