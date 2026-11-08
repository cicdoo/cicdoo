# Odoo Connect (Chrome extension)

Manifest V3, vanilla JS, no build step. Works with Odoo 17–20 (JSON-2 API, with
`/web/dataset/call_kw` session-cookie fallback). Features: projects, my tasks
(quick-create with assignees and tags, stage change; relational fields are searchable combo boxes querying Odoo as you type), Discuss (channels plus direct messages and group chats: read/reply, unread badge and desktop notifications via 60s polling; starting a new chat is not supported),
multiple connections/databases. Light/dark theme follows the browser.

## Install (unpacked)
`chrome://extensions` → Developer mode → Load unpacked → select this folder
(or unzip the release ZIP first).

## API key
In Odoo: Preferences → Account Security → New API Key. Paste it in the
extension's Settings page together with server URL, database and login.
If the server hides the database list, type the database name manually.

## Build
`python tools/build_zip.py` → `odoo_connect_extension-<version>.zip`
