# Button Action Queue — Module Documentation

**Technical name:** `button_action_queue`
**Version:** 18.0.1.1.0
**Dependencies:** `web`, `mail`, `bus`
**Author:** Barameg

---

## Purpose

Allows specific wizard or model method calls (triggered by button clicks) to be **intercepted and deferred** to a background thread instead of running synchronously. After the job finishes the requesting user receives:

- A **live UI notification** (bus) with optional download buttons if files were generated.
- An **email** with job details and file attachments.
- A **persistent log record** visible in the back-end queue log.

---

## File Structure

```
button_action_queue/
├── __manifest__.py
├── __init__.py
├── controllers/
│   └── main.py                        # HTTP call_button interceptor
├── models/
│   ├── __init__.py
│   ├── button_action_queue.py         # Configuration model
│   ├── model_actions.py               # Method registry helper
│   └── queue_button_action.py         # Execution log + worker
├── data/
│   ├── ir_cron_data.xml               # Scheduled action (fallback)
│   └── mail_template_data.xml         # Email template
├── security/
│   └── ir.model.access.csv
├── static/src/
│   └── queue_notification_service.js  # Custom bus notification handler
└── views/
    ├── button_action_queue_views.xml
    └── menu_views.xml
```

---

## Models

### 1. `button.action.queue` — Queue Rules (`models/button_action_queue.py`)

Configuration records that define which `(model, method)` pairs should be deferred.

| Field | Type | Description |
|---|---|---|
| `model_id` | Many2one `ir.model` | Target model |
| `model_name` | Char (related) | Stored technical name of the model |
| `action_id` | Many2one `model.actions` | The method to intercept, domain-filtered by model |
| `action_name` | Char (computed) | Technical method name, stored |
| `active` | Boolean | Enables/disables the rule |

**SQL constraint:** `(model_id, action_id)` must be unique.

**Key method:**
- `is_queued(model_name, action_name)` — `@api.model`; returns `True` if an active rule exists for the pair. Called by the HTTP controller.

**Onchange `model_id`:**
Clears `action_id`, then calls `model.actions.populate_for_model(model_id)` to auto-populate the available methods dropdown.

---

### 2. `model.actions` — Method Registry (`models/model_actions.py`)

Caches the list of public methods for each model so they can be selected in the configuration form.

| Field | Type | Description |
|---|---|---|
| `model_id` | Many2one `ir.model` | Owner model |
| `name` | Char | Python method name |

**Key method:**
- `populate_for_model(model_id)` — Inspects the model instance with `dir()`, filters out private methods (starting with `_`), then bulk-creates any that are not yet recorded. Idempotent.

---

### 3. `queue.button.action` — Execution Log (`models/queue_button_action.py`)

Each deferred call creates one record here. Records progress through states and store results.

#### Fields

| Field | Type | Description |
|---|---|---|
| `model_name` | Char | Model that was called |
| `action_name` | Char | Method name |
| `args_json` | Text | Positional args serialised as JSON. `args[0]` = record IDs list |
| `kwargs_json` | Text | Keyword args serialised as JSON |
| `state` | Selection | `pending` → `running` → `done` / `failed` |
| `user_id` | Many2one `res.users` | User who triggered the action; notified on completion |
| `error_message` | Text | Full traceback on failure |
| `attachment_ids` | Many2many `ir.attachment` | Generated files (reports/downloads) |
| `record_ids_display` | Char (computed) | Human-readable `args[0]` for the list view |

Many2many relation table: `queue_button_action_attachment_rel`
Columns: `queue_action_id`, `attachment_id`

#### Execution Flow

```
call_button (HTTP) → queue.button.action.create() → action_process_async()
                                                           │
                                              _dispatch_thread(id)
                                                           │
                                    [new OS thread + new DB cursor]
                                                           │
                                              _execute_item()
                                          ┌────────────────┴───────────────┐
                                   write state=running              commit
                                          │
                                   _run_method()        ← reproduces original RPC call
                                          │                 under the original user
                                   _process_action_result(result)
                                          │
                              ┌───────────┴────────────┐
                     ir.actions.report          ir.actions.act_url
                              │                         │
                _generate_report_attachment()   _handle_act_url_result()
                              │                         │
                         ir.actions.report._render()    │  parse URL params
                              │                         │  read Binary field
                         base64-encode content          │  decode base64
                              └──────────┬──────────────┘
                                  ir.attachment.create()
                                  write attachment_ids [(4, id)]
                                          │
                                   write state=done
                                          │
                                   _notify_success()
                                    ├── _send_bus_notification()
                                    └── _send_email()
```

On exception: `rollback()` → `write state=failed + error_message` → `_notify_failure()`.

#### `_run_method()`

Deserialises `args_json` and `kwargs_json`, creates an environment under the **original user** (`self.env(user=self.user_id.id)`), then calls `odoo.api.call_kw()` — identical to the original HTTP call.

#### `_process_action_result(result)`

Checks what `_run_method()` returned:

| Returned `type` | Handler |
|---|---|
| `ir.actions.report` | `_generate_report_attachment()` |
| `ir.actions.act_url` | `_handle_act_url_result()` |
| anything else / `None` | ignored |

#### `_generate_report_attachment(action)`

Used when the method returns an `ir.actions.report` dict (standard Odoo report wizard pattern).

1. Reads `report_name` from the action dict.
2. Resolves `res_ids` from `action['res_ids']`, `action['context']['active_ids']`, or falls back to `args[0]`.
3. Calls `ir.actions.report._render(report_name, res_ids, data=...)` — returns `(content_bytes, file_extension)`.
4. Maps extension → MIME type via `_REPORT_MIME_TYPES` dict.
5. Creates `ir.attachment` with `base64.b64encode(content)`.
6. Links to `attachment_ids`.

**MIME type map:**

```python
_REPORT_MIME_TYPES = {
    'pdf':  'application/pdf',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'xls':  'application/vnd.ms-excel',
    'csv':  'text/csv',
    'html': 'text/html',
    'text': 'text/plain',
    'txt':  'text/plain',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
}
```

#### `_handle_act_url_result(action)`

Used when the method returns an `ir.actions.act_url` dict — the pattern used by wizards that store the output in a `fields.Binary` field and return a `/web/content/?model=X&id=Y&field=Z&filename_field=W` URL.

1. Parses the URL with `urllib.parse.urlparse` + `parse_qs`.
2. Extracts `model`, `id`, `field`, `filename_field` from query params.
3. Browses the record with `sudo()`.
4. Reads the binary field value — Odoo ORM returns this **already base64-encoded**:
   - `bytes` → `.decode()` to get the base64 string.
   - `str` → use as-is.
   - **Never re-encode** — double-encoding corrupts the file.
5. Creates `ir.attachment` and links to `attachment_ids`.

#### Threading

```python
def _process_item_in_thread(dbname, queue_item_id):
    reg = odoo.registry(dbname)           # module-level function
    with reg.cursor() as cr:
        env = api.Environment(cr, odoo.SUPERUSER_ID, {})
        item = env['queue.button.action'].browse(queue_item_id)
        item._execute_item()
        cr.commit()
```

- Each job runs in its own **daemon thread** with its own **DB cursor**.
- `SUPERUSER_ID` is used for the environment; the actual method call uses the original user's environment via `self.env(user=self.user_id.id)`.
- `odoo.registry(dbname)` is the correct Odoo 18 call (older versions used `odoo.modules.registry.Registry(dbname)`).

---

## Controller (`controllers/main.py`)

Extends `odoo.addons.web.controllers.dataset.DataSet`.

**Override:** `call_button(model, method, args, kwargs, path=None)`

1. Calls `button.action.queue.is_queued(model, method)`.
2. If **not queued** → falls through to `super().call_button(...)` (normal sync execution).
3. If **queued**:
   - Checks for a duplicate (`pending` or `running`) record with the same `(model, method, args_json)` → returns a warning notification if found.
   - Creates `queue.button.action` record.
   - Calls `action_process_async()` to start the background thread.
   - Returns an `ir.actions.client` / `display_notification` action immediately so the UI is unblocked. Includes `'next': {'type': 'ir.actions.act_window_close'}` to close the wizard dialog.

---

## Notifications

### Bus (live UI) — `_send_bus_notification()`

Sends to `self.user_id.partner_id` via `bus.bus._sendone()`.

- **Without attachments** → channel `simple_notification`, standard Odoo payload.
- **With attachments** → channel `queue_action_notification`, payload includes:

```json
{
  "type": "success",
  "title": "Action Completed",
  "message": "...",
  "sticky": true,
  "links": [
    { "name": "report.xlsx", "url": "https://host/web/content/42?download=true" }
  ]
}
```

The `links` array cannot use `simple_notification` because download buttons require JavaScript `onClick` functions that cannot be serialised over the wire. The custom channel solves this.

### Custom JS service (`static/src/queue_notification_service.js`)

Registered as an Odoo service via `registry.category("services").add(...)`.

```javascript
bus_service.subscribe("queue_action_notification", ({ title, message, type, sticky, links }) => {
    const buttons = (links || []).map((link) => ({
        name: link.name,
        primary: true,
        onClick: () => window.open(link.url, "_blank"),
    }));
    notification.add(message, { title, type, sticky, buttons });
});
```

Each link becomes a **primary button** in Odoo's notification widget. Clicking it opens the download URL in a new tab.

Asset bundle: `web.assets_backend`.

### Email — `_send_email()`

Uses mail template `button_action_queue.email_template_action_result`.

- Template is Jinja2-rendered with context `success=True/False` and `base_url`.
- On success with attachments: passes `email_values={'attachment_ids': [(4, att.id), ...]}` to `template.send_mail()` so files are attached to the outgoing email.
- Template body includes a table of job details and a clickable download link per attachment.

> **Odoo 18 API note:** `mail.template` no longer has `generate_email()`. Use `send_mail(res_id, email_values=...)` which returns the `mail.mail` id. The batch version is `send_mail_batch()`.

---

## Data

### `data/ir_cron_data.xml` (`noupdate="1"`)

Scheduled action runs every **1 minute**, calls `queue.button.action._process_queue()`.
This is a **fallback / compatibility hook** — in practice items are processed immediately via threads on creation. `_process_queue()` catches any items that may have missed their thread dispatch.

### `data/mail_template_data.xml` (`noupdate="0"`)

`mail.template` record bound to `queue.button.action`.
Subject, `email_to`, and body are Jinja2 templates. The body renders conditionally on `ctx.get('success')` and iterates `object.attachment_ids` to emit download links.

---

## Security (`security/ir.model.access.csv`)

| Model | Group | R | W | C | D |
|---|---|---|---|---|---|
| `model.actions` | `base.group_user` | ✓ | ✓ | ✓ | ✓ |
| `button.action.queue` | `base.group_user` | ✓ | | | |
| `button.action.queue` | `base.group_system` | ✓ | ✓ | ✓ | ✓ |
| `queue.button.action` | `base.group_user` | ✓ | | ✓ | |
| `queue.button.action` | `base.group_system` | ✓ | ✓ | ✓ | ✓ |

Regular users can create log records (the controller creates them with `sudo()`) and read them. Only system administrators can modify or delete configuration rules and log records.

---

## Menu

Under **Settings → Technical → Action Queue**:

| Menu item | Action |
|---|---|
| Queue Rules | `action_button_action_queue` — list/form of `button.action.queue` |
| Action Queue Log | `action_queue_button_action_log` — list/form of `queue.button.action` |

---

## Porting to Another Odoo Version

### Odoo 16 / 17

| Area | Change needed |
|---|---|
| `mail.template.send_mail()` | Available in 16/17 — `email_values` param also exists. No change needed. |
| `ir.actions.report._render()` | Available from Odoo 15+. No change needed. |
| `bus.bus._sendone()` | API is the same. No change needed. |
| JS service registration | Same OWL + registry pattern from Odoo 16+. No change needed. |
| `call_kw` import | `from odoo.api import call_kw` — same since Odoo 14. |
| `odoo.registry(dbname)` | In Odoo 16 this also works. In very old versions use `odoo.modules.registry.Registry(dbname)`. |
| View `invisible=` syntax | Odoo 16 uses `attrs="{'invisible': [...]}"` — replace `invisible="not field"` with `attrs`. |
| `optional="show"` on list fields | Available since Odoo 14. No change needed. |

### Odoo 14 / 15

| Area | Change needed |
|---|---|
| `mail.template` | In Odoo 14/15 `generate_email(res_ids, fields)` exists. Replace `send_mail(res_id, email_values=...)` with `generate_email` + `mail.mail.create()` + `send()`. |
| JS assets | Use `web.assets_backend` entry in `__manifest__['assets']` — same from Odoo 15. In Odoo 14 use `<template>` + `<xpath>` in a `assets.xml` file instead. |
| OWL / service registry | Odoo 14 uses legacy Widget system, not OWL services. The JS notification service needs to be rewritten as a Widget or AbstractService. |
| `ir.actions.report._render()` | In Odoo 14 use `_get_report_from_name()` + `render_qweb_pdf()` / `render_qweb_xlsx()` directly on the report record. |

---

## Key Odoo 18 API Notes (for reference)

- `ir.actions.report._render(report_ref, res_ids, data=None)` → `(bytes, extension_str)`
- `ir.actions.report._get_report_from_name(report_name)` → `ir.actions.report` record
- `fields.Binary` ORM reads return **base64-encoded bytes** — decode to string for `ir.attachment.datas`, do not re-encode.
- `mail.template.send_mail(res_id, force_send, email_values, email_layout_xmlid)` → `int` (mail.mail id)
- `bus.bus._sendone(partner, channel_name, payload_dict)` — channel is a plain string
- `simple_notification` channel payload: `{type, title, message, sticky}` — rendered as plain text, no HTML.
- Custom bus channels work the same way; JS side uses `bus_service.subscribe(channel, handler)`.
