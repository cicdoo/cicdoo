# Security scan and hardening report

Instance: staging, Odoo 13.0 ee. Scan date: 2026-11-02. Read-only audit; nothing in `/opt/odoo/ce`, `/opt/odoo/ee` or the instance configuration was changed.

## 1. Executive summary

- **Odoo 13.0 is end-of-life upstream** and gets no security fixes. The main structural fix is an upgrade to a supported version. Everything below is mitigation.
- **Most serious finding (customer code):** `chunk_upload` exposes unauthenticated `auth='public'` endpoints that create `ir.attachment` records with `sudo()`, linked to any caller-chosen `res_model`/`res_id`. Anyone can write attachments onto arbitrary records, with no size, type or rate limit (F-01 to F-04). The module is currently **not installed** here, so it is not exposed on this instance today.
- **Compatibility warning:** both custom addons use Odoo 17+ APIs (`type='jsonrpc'`, `odoo.addons.mail.tools.discuss.Store`, `request.make_json_response`). They will not load on 13.0 as written (F-09). The `mail` module is also not installed.
- **Python libraries are old**, from the early-2019 pins (Werkzeug 0.14.1, Jinja2 2.10.1, lxml 4.3.2, Pillow 5.4.1, PyPDF2 1.26.0, requests 2.21.0, urllib3 1.24.3). Each has published CVEs (section 4). Whether Odoo actually exposes each one varies.
- **Instance config is mostly sound:** `list_db = False`, `proxy_mode = True`, `without_demo = True`, bounded worker limits. Gaps: no `dbfilter`, no `db_name`, and the `admin_passwd` is stored in plain text (not a pbkdf2 hash).
- **Upstream code patterns reviewed** (grep-level triage, not a full audit): no `pickle.loads`/`yaml.load` of untrusted data, XML parsing defaults to `resolve_entities=False` (`ce/odoo/tools/misc.py:64`), and `os.system` appears only in IoT-box code (`hw_*`), which is not installed here. The large `auth='none'`/`'public'`/`csrf=False` route counts are mostly intended (payment callbacks, IoT box, RPC). They are an attack surface to keep minimal, not confirmed bugs.

## 2. Scope and method

- **Baseline:** 11 modules installed: `base base_import web web_cohort web_diagram web_editor web_enterprise web_gantt web_grid web_kanban_gauge web_tour`. Only these are reachable here, so findings in uninstalled modules (website, payment_*, pos_*, hw_*, mail, portal, auth_signup) are latent, not live.
- **Version:** `ce/odoo/release.py` gives `version_info = (13, 0, 0, FINAL, 0)`; both checkouts are on branch `13.0`. The commit hash could not be recorded: the container's git refuses to read `/opt/odoo/ce` and `/opt/odoo/ee` ("dubious ownership"), and `safe.directory` via `-c` is not honoured by this git (2.20.1). Their working trees were not modified by this task (no writes were made there).
- **Static review:** targeted `grep` over `ce/odoo`, `ce/addons` and `ee` (tests and static assets excluded) for SQL built by string formatting, `pickle`/`yaml.load`/`os.system`/`shell=True`, `csrf=False`, `md5`/`sha1`, and `XMLParser` use, followed by manual reading of selected hits. bandit and semgrep are not installed and were not fetched, so there was no automated scanner pass.
- **Config and DB review:** read-only queries and a read of `odoo.conf`. No secrets or hashes are printed here.
- **Custom addons:** `button_action_queue` and `chunk_upload` were read in full for controllers, models and access rules.
- **No dynamic or penetration testing** was run.

## 3. Findings

| ID | Severity | Component | Location | Description | Exploitability | Remediation |
|----|----------|-----------|----------|-------------|----------------|-------------|
| F-01 | High | chunk_upload | `controllers/controllers.py:136` (`finalize_upload`, route at :84) | `auth='public'` endpoint creates `ir.attachment` via `sudo()` with caller-supplied `res_model`/`res_id`/`thread_model`/`thread_id` (:130-135). No check the caller may write to that record. | Unauthenticated: init a session, upload, finalize with any model/id. Can attach files to any record (e.g. res.partner, mail messages), bypassing ACLs and record rules. | Require `auth='user'`, or validate a signed access token. Check `record.check_access_rights('write')`/`check_access_rule` on the target. Drop `sudo()` or limit it to the narrow create. |
| F-02 | High | chunk_upload | `controllers/controllers.py:36,14` | `/chunk_upload/init` and `/upload` are public with no auth, rate limit or quota. Each chunk is stored in the DB (`data`, `attachment=False`, models.py:51). | Unauthenticated disk/DB exhaustion and storage abuse. The default chunk size is 90 MB (`controllers/session.py:15`) and the number of chunks is unbounded. | Require auth. Cap `total_chunks`, total bytes and open sessions per user/IP. Enforce `limit_request`/max size. Rate limit at the proxy. |
| F-03 | Medium | chunk_upload | `controllers/controllers.py:127` | Filename and content are accepted as-is, with no MIME or extension allow-list. Attachments of type HTML/SVG served from the Odoo origin can lead to stored XSS. | Combined with F-01, an attacker can plant a script-bearing attachment on a record viewed by staff. | Allow-list types. Force `Content-Disposition: attachment`. Reuse core attachment mimetype handling. |
| F-04 | Medium | chunk_upload | `controllers/controllers.py:157-173` (`abort_upload`) | Public, `sudo()`; deletes the session and chunks for any known token. | Token is a UUID4, so it is hard to guess. Low risk unless tokens leak, but the same endpoint tier has no auth. | Bind the session to the creating user/session. |
| F-05 | Medium | chunk_upload | `security/ir.model.access.csv` | Internal users get full CRUD on `chunk.upload.session` and `.chunk`; `base.group_public` gets create on both. No record rules. | An internal user can read or delete other users' in-flight chunks and session tokens. Public create is unnecessary since the controller uses `sudo()`. | Remove the public ACL. Limit users to their own sessions with a record rule, or make the models system-only. |
| F-06 | Low | chunk_upload | `controllers/session.py:11` | Overrides `/web/session/get_session_info` (`auth='none'`) to add a config value. Only a chunk size is leaked. | None meaningful. | Fine, but it is an `auth='none'` override of a core route; keep it minimal. |
| F-07 | Medium | button_action_queue | `controllers/main.py:16-62` | Queues arbitrary `(model, method, args, kwargs)` from the client, gated only by `is_queued(model, method)`. The queue record is created with `sudo()`. Not verified here whether `_execute_item` runs under the queuing user or as superuser (`models/queue_button_action.py:86-98` uses `sudo()` for state writes only). | If the worker executes as superuser, a user could run an allow-listed method on records they cannot access. Needs confirmation by reading the executor. | Run items with `.with_user(user_id)`. Check `check_access_rights`/`check_access_rule` at enqueue time. Validate `args` ids. |
| F-08 | Low | button_action_queue | `security/ir.model.access.csv` | `base.group_user` has full CRUD on `model.actions` and create on `queue.button.action`. | Internal users can create queue entries directly, bypassing controller checks. | Restrict create to the controller path (system group) or add record rules. |
| F-09 | Medium (availability) | both addons | `chunk_upload/controllers/controllers.py:5,14`; `button_action_queue/controllers/main.py:7` | Imports and APIs that exist only in Odoo 17+ (`odoo.addons.mail.tools.discuss`, `type='jsonrpc'`, `make_json_response`, `odoo.addons.web.controllers.dataset`). | Modules would fail to load or install on 13.0. Both are currently uninstalled. | Confirm the target version. Port to 13.0 (`type='json'`, `request.make_response`) or run these on the right version. |
| F-10 | Medium | odoo.conf | `/opt/odoo/odoo.conf` | No `dbfilter` and no `db_name`. | On a multi-DB server any visible DB is selectable by host. `list_db=False` hides the list but not the names. | Set `dbfilter = ^<dbname>$` or `db_name`. |
| F-11 | Medium | odoo.conf | `/opt/odoo/odoo.conf` | `admin_passwd` is stored as a plain value (22 chars), not a passlib hash. | Anyone able to read the file learns the master password. Mostly relevant if `/web/database/*` is reachable. | Store a pbkdf2 hash (`odoo-bin --save` after `crypt_context.hash`), and use a long random value. Limit file permissions. |
| F-12 | Info | database | `res_users` | Only `admin` (active) and `public` (inactive) logins exist. No demo user, no demo data (`without_demo=True`, 0 modules with demo). `web.base.url` is `http://localhost:8069`. | None. | Set `web.base.url` to the public HTTPS URL and freeze it (`web.base.url.freeze`) before enabling mail, portal or payments. The `admin` login is predictable; consider renaming and enabling 2FA (enterprise `auth_totp` if available). |
| F-13 | Low | ce/odoo/service/server.py:1153 | `shell=True` | `subprocess.call('net stop {0} ...'.format(nt_service_name), shell=True)`. | Windows service restart only; the value comes from config. Not exposed. | None needed. |
| F-14 | Info | ce/addons/hw_posbox_homepage | `controllers/main.py:134-284` | Many `auth='none', cors='*', csrf=False` routes plus `os.system` (:309). | IoT-box code, not installed here. | Do not install `hw_*` on a server instance. |
| F-15 | Info | ce/addons/base_import_module | `controllers/main.py:29` | `/base_import_module/login_upload` is `auth='none', csrf=False`; authenticates with a login/password and requires an admin (`check_user` at :21-25). | Allows brute-forcing admin credentials over this route, and module upload by an admin (code execution by design). Module is not installed. | Do not install it in production, or block the route at the proxy. |
| F-16 | Info | ce/odoo/addons/base/controllers/rpc.py | `:52,:65` | `/xmlrpc` and `/xmlrpc/2` are `auth='none', csrf=False`. | Standard API; allows credential brute forcing. | Rate limit and restrict at the proxy, or use API keys on a newer version. |
| F-17 | Info | ce/odoo/addons/base/models | `ir_sequence.py:26,46,52,53,68`; `ir_model.py:149,195,197,616,638` | `cr.execute` with `%` formatting. These interpolate sequence names, `_table` names or integer ids, not request values. | Not exploitable as read; they are internal identifiers. | None. About 100 such hits exist in total across ce and ee; the ones sampled were of this kind. A full review per module is recommended before relying on this. |

## 4. Dependency CVEs

Mapped from knowledge, **not** checked against a live advisory feed (no scanner was available and no network lookup was done). Verify against current advisories before acting. Versions are from `pip freeze` in `/opt/odoo/venv`.

| Package | Installed | Known issues (examples) | Exposure in Odoo 13 | Suggested minimum |
|---------|-----------|------------------------|---------------------|-------------------|
| Werkzeug | 0.14.1 | Debugger RCE and path-handling advisories in later fixes (e.g. CVE-2019-14806 weak debugger PIN, CVE-2023-25577 multipart DoS, CVE-2023-46136) | The debugger is only active with `--dev`; do not use it in production. Multipart DoS applies to uploads. | 0.16.1 is the highest Odoo 13 is generally run with; later versions need patches. Rely on the reverse proxy for body limits. |
| Jinja2 | 2.10.1 | CVE-2019-10906 is fixed in 2.10.1; sandbox escapes fixed in 2.10.3 and 2.11.3 (CVE-2020-28493 ReDoS in urlize) | Used mainly by reports/IoT, limited | 2.11.3 |
| lxml | 4.3.2 | CVE-2021-43818 (HTML cleaner), CVE-2020-27783 | `html_sanitize` in `mail`/`web_editor` uses lxml's cleaner | 4.6.5 |
| Pillow | 5.4.1 | Many CVEs (image decoding overflows, DoS), e.g. CVE-2020-35653, CVE-2021-25287/8, CVE-2022-22817 | Reachable through image uploads and avatar processing | 6.2.2 is documented-compatible with 13.0; later versions need testing |
| PyPDF2 | 1.26.0 | CVE-2023-36464 (infinite loop on crafted PDF) | Only where PDFs are merged or parsed | 1.28.x or newer (rename to pypdf) |
| requests | 2.21.0 | CVE-2023-32681 (proxy header leak), CVE-2024-35195 | Outbound calls (webhooks, IAP) | 2.31+ |
| urllib3 | 1.24.3 | CVE-2019-11324, CVE-2020-26137, CVE-2021-33503 | Via requests | 1.26.18 |
| psycopg2 | 2.7.7 | No relevant security CVE known to me | n/a | n/a |
| reportlab | 3.5.13 | CVE-2023-33733 (code execution through crafted paragraph markup) | PDF reports built from user-supplied text | 3.6.13 |
| xlrd / XlsxWriter / passlib / qrcode / zeep / Babel / docutils | 1.1.2 / 1.1.2 / 1.7.1 / 6.1 / 3.2.0 / 2.6.0 / 0.14 | Older but no high-severity item I can confirm | Low | Update opportunistically |

## 5. Config hardening checklist

- [x] `list_db = False`
- [x] `proxy_mode = True` (ensure the proxy strips client `X-Forwarded-*` headers)
- [x] `without_demo = True`, no demo data
- [x] worker and memory/time limits set
- [ ] `dbfilter` / `db_name` (F-10)
- [ ] hashed `admin_passwd` (F-11); also block `/web/database/*` at the proxy
- [ ] HTTPS only, HSTS, and a correct `web.base.url`
- [ ] Block or rate limit `/xmlrpc*`, `/jsonrpc`, `/web/login`; consider fail2ban
- [ ] Set proxy body-size limits (Werkzeug 0.14 has no request size limits)
- [ ] `log_level = info` is fine; make sure logs do not hold secrets and are rotated
- [ ] Keep `base_import_module` and `hw_*` uninstalled
- [ ] Do not run with `--dev`

## 6. Prioritised actions

1. Plan the migration off 13.0 (end-of-life).
2. Do not install `chunk_upload` as it stands. Fix F-01 to F-05 first (auth, target-record access check, quotas, ACLs, type allow-list).
3. Confirm the target Odoo version for both custom addons (F-09).
4. Set `dbfilter`, hash `admin_passwd`, and restrict `/web/database/*`, `/xmlrpc*` and login at the proxy (F-10, F-11, F-15, F-16).
5. Upgrade Pillow, lxml, Werkzeug, Jinja2, requests/urllib3, reportlab and PyPDF2 to the highest versions that pass your regression tests (section 4).
6. Review `button_action_queue` executor privileges (F-07).
7. Pull the latest 13.0 commits of ce and ee (last public security patches).

## 7. Limitations

- Static, grep-level review with manual triage of a sample. It is not a complete audit of about a thousand modules, and no automated scanner (bandit, semgrep, pip-audit) was run.
- The ce/ee commit hashes could not be recorded (git ownership check).
- CVE mapping is from memory, so versions and IDs need verification.
- No runtime or penetration tests. Findings F-07 and F-17 rest on partial reading.
- Uninstalled modules were reviewed only superficially, since they are not reachable on this instance.
