# Session IP Binding

Backport of the 20.0 module to Odoo 15.0. Binds an authenticated session to
the IP address (`request.httprequest.remote_addr`) of its first request. A
request from another address logs the session out (`session.logout`, which
rotates the session id) and raises `SessionExpiredException`, so the user is
redirected to the login page.

Settings (Settings > Session IP Binding): enable flag and mode
(`exact`, or `subnet` = /24 for IPv4, /64 for IPv6).

The check hooks `ir.http._authenticate`. Limits: websocket/bus and API-key
requests are not covered. Behind a proxy, `proxy_mode = True` is required so
that the client IP is read from `X-Forwarded-For`.
