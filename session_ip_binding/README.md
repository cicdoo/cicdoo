# Session IP Binding

Backport of the 20.0 module to Odoo 15.0. Binds an authenticated session to
the IP address (`request.httprequest.remote_addr`) of its first request. A
request from another address logs the session out (`session.logout`, which
rotates the session id) and raises `SessionExpiredException`, so the user is
redirected to the login page.

Settings (Settings > Session IP Binding): enable flag, mode
(`exact`, or `subnet` = /24 for IPv4, /64 for IPv6), and the Connect As
session lifetime.

## CICDoo Connect As

CICDoo's sessions script creates one session per internal user every few
minutes and hands that same sid to every Connect As click for the user, so it
is shared by design and carries the `cicdoo_connect_as` marker. Binding it
would lock it to whoever clicked first and log everyone else out (and, through
the logout, the first person too).

A request that arrives with a marked session is therefore never bound.
Instead it gets a new session of its own: the shared session's data is copied,
a fresh sid and session token are made, and the copy is bound to this
request's address and becomes the browser's cookie. The shared session is not
written, so other Connect As clicks keep working. From then on the new session
is enforced like any other one.

Exchanged sessions are logged out `connect_as_ttl_hours` after the exchange
(default 24, 0 = no limit): `logout()` rotates the session, which deletes its
file. Abandoned ones are removed by Odoo's own session GC, which deletes
session files untouched for 7 days.

The check hooks `ir.http._authenticate`. Limits: websocket/bus and API-key
requests are not covered. Behind a proxy, `proxy_mode = True` is required so
that the client IP is read from `X-Forwarded-For`.
