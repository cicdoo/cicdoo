# Odoo 19.0 CE/EE performance & design scan

Scope: `/opt/odoo/ce` (addons + `odoo/` core), `/opt/odoo/ee`, and the customer addons in this repository.
Date: 2026-11-22. Nature: **static analysis only**. Upstream code was not modified.

## 1. Executive summary

* A Python `ast` scan found a large number of *candidate* patterns. Candidates are not defects. Only the findings in section 3 were opened and read by hand (about 45 sites); the rest are raw counts and still need triage.
* The confirmed upstream issues are mostly **per-record queries inside `_compute_*` methods** (N+1), **un-limited `search([])`**, and **`search_count(...) > 0` existence checks**. Each is small on its own. They matter on large tables or on multi-record reads (list views, exports, imports, mass actions).
* The customer addons are in good shape. `session_db` and `s3_filestore` use set-based SQL and batch loops. The only actionable items are low-risk (section 7).
* This instance has only **20 installed modules** (`web*`, `base`, `bus`, `iap`, `auth_*`, `html_editor`, `api_doc`, `rpc`, and a few others), so almost all upstream findings below are **latent**: they apply only once the module is installed. The `account`, `stock`, `crm`, `point_of_sale`, `mail`, `project`, `website` and `product` modules are not installed here.
* **External calls (section 11).** A separate scan of HTTP, SMTP, S3, subprocess, socket and `sleep` calls found about 360 network call sites in `ce`/`ee`. **31 have no visible `timeout=`** (13 in `ce`, 18 in `ee`; some pass it through `**kwargs`, so this is an upper bound). Eight of those sit in controllers or controller helpers. On this instance (`workers = 2`, `limit_time_real = 240`, `max_cron_threads = 1`) one hung call holds half the HTTP capacity. Two customer-addon items matter: `pos_elavon` blocks a worker up to 120 s per card payment (by design), and the `odoo_partner_scraper` cron tick can run longer than `limit_time_real_cron` in a worst case. No customer addon is installed on this DB.
* The Odoo log has no slow-query or slow-request warnings. `pg_stat_statements` is not installed (extensions: `plpgsql`, `pg_trgm`), so no query statistics were available. The DB is 24 MB, so timings here are not representative.

## 2. Methodology and limits

1. `/tmp/scan/scan.py` and `scan2.py` (not committed) walk every `.py` file outside `tests/`, `migrations/`, `demo/`, `iot_drivers/` and `test_*`. They flag ORM calls inside `for`/`while`/comprehensions, `cr.execute` in loops or with string formatting, `search([])` without `limit`, `search_count(...) cmp`, `len(search(...))`, `.commit()` and `time.sleep`. `scan2.py` then restricts to `_compute*`, `@api.depends`, onchange, `@route`, controller and `_cron*` functions.
2. Grep scans over JS/XML for `setInterval`, `t-foreach` without `t-key`, and RPC awaits inside `for`.
3. Hand review of the sites listed in section 3, then ranking by frequency, data size and whether the path is interactive.
4. Instance cross-check: installed modules, Odoo log, Postgres FK/index catalog.
5. External-call scan (section 11): `/tmp/extscan/ext.py` (not committed), an AST walk over `ce`, `ee` and the 8 customer addons, skipping `tests/`, `migrations/`, `upgrades/`, `demo/`, `static/`, `iot_drivers/` and `test_*`. Method, classes and counts are in section 11.

Limits:
* The AST scan treats the iterable of a `for`/comprehension as "inside the loop". Many hits (for example `for a, n in env[...]._read_group(...)`) are **false positives** (the query runs once). That is why raw counts are far above confirmed findings.
* Row counts and call frequency are not known statically. Loops over companies, websites or journals are usually bounded.
* The counts of `.filtered(lambda` (about 2,800 in CE and 2,100 in EE) are not a finding: they are in-memory operations. They only matter on very large recordsets.
* The earlier "0 N+1 in ee" figure was a grep path error. The AST scan finds 523 `search` calls in loops in `ee`, before triage.

### Raw AST counts (candidates, not defects; tests/migrations excluded)

| Pattern | ce addons | ee | odoo core |
|---|---|---|---|
| search in loop/comprehension | 462 | 523 | 47 |
| search_count in loop | 87 | 49 | 7 |
| `_read_group` in loop (mostly false positives) | 102 | 67 | 1 |
| `search([])` with no `limit` | 138 | 107 | 12 |
| `search_count(...)` compared to a value | 23 | 13 | 5 |
| `cr.execute` in loop | 27 (13 in `upgrades/`) | 19 | 51 |
| `cr.execute` with f-string / `%` | 30 | 19 | 13 |
| `.commit()` | 109 | 94 | 23 |
| `time.sleep` | 12 | 6 | 11 |
| write/create/unlink in a loop | 413 | 334 | 22 |

Of the loop searches, **388** sit directly in `compute`/`depends` functions, 29 in controller helpers, 16 in `@route`, 20 in `_cron*` and 8 in onchange. Modules with the most compute hits: `account` 23, `stock` 19, `mrp` 13, `web_studio` 12, `mail` 11, `l10n_be_hr_payroll` 11, `point_of_sale` 10, `product` 8.

## 3. Findings table (hand-reviewed)

Severity: High = interactive or multi-record path on a table that grows; Medium = bounded or less frequent; Low = minor.
"Installed" = module is installed on this instance (none of these are, except where noted).

| ID | Sev | Location | Pattern | Why slow | Suggested fix |
|---|---|---|---|---|---|
| P-01 | High | `ce/addons/stock/models/stock_picking.py:831` (`_compute_state`) | `search([('picking_id','in',self.ids)])` then per-move Python | Loads every move of every picking just to derive state; runs on every move state change | Use `_read_group` on `(picking_id, state)`, or read `move_ids` through prefetch |
| P-02 | High | `ce/addons/product/models/product_product.py:379` and `product_template.py:216` | `search_count` per record in a compute loop | One query per product, on list views and exports of many products | One `_read_group` on `res_id`, then map |
| P-03 | High | `ce/addons/point_of_sale/models/pos_session.py:284-285` | `search_count` and `search` per session in a loop, with `in session.ids` (the domain uses the whole recordset, not `session.id`) | Per-record queries, and the domain is wrong for multi-record batches (same count on every record) | `_read_group` by `pos_session_id`, and map per session |
| P-04 | High | `ce/addons/crm/models/crm_lead.py:665` (`_compute_potential_lead_duplicates`) | 2 to 4 `search` per lead | Several queries per lead on form and list; `active_test=False` makes scans larger | Batch by email/phone with `_read_group`, or compute lazily |
| P-05 | High | `ce/odoo/addons/base/models/res_partner.py:479,487` (`_compute_same_vat_partner_id`) | `search(limit=1)` x2 per partner | Runs on partner create or write for large imports; needs an index on `vat` | Add `index='btree_not_null'` on `vat` and `company_registry`; skip when unchanged |
| P-06 | High | `ce/addons/product/models/product_category.py:42` | `categ.search([('id','child_of',categ.ids)])` inside `for categ in self` | `child_of` is a recursive query repeated per category, and it is wrongly given `categ.ids`, not the single category | One `child_of` search outside the loop, or use `parent_path` |
| P-07 | Med | `ce/addons/account/models/account_move.py:1517` | `search(domain)` for every move in `for move in self` | Per-invoice query for the payments widget on list views | Prefetch outstanding lines for all partners in one query |
| P-08 | Med | `ce/addons/account/models/account_report.py:336,489` | `while search_count(name) > 0` loop | One query per retry on copy | Single `search` with `ilike` prefix, then pick the next free suffix |
| P-09 | Med | `ce/addons/account/models/account_bank_statement.py:144,164` | `search` per statement in `_compute_balance_start` | Query per record on large reconciliation lists | Group by journal once |
| P-10 | Med | `ce/addons/account/models/sequence_mixin.py:413` | `UPDATE` per candidate sequence inside `while True` | Retries one statement per number; intentional (avoids subtransactions, see comment) | By design (see section 8) |
| P-11 | Med | `ce/addons/point_of_sale/models/res_config_settings.py:260,323` | `search([])` on `pos.category` and `product.pricelist` in config computes | Unlimited, but run only on Settings | Low risk; domain by company |
| P-12 | Med | `ce/addons/mail/wizard/mail_template_preview.py:64` | `env[model].search_count([])` | Full table count on any model (messages, move lines) when previewing a template | `search(limit=1)` |
| P-13 | Med | `ce/addons/l10n_latam_base/models/l10n_latam_identification_type.py:20` | `len(self.search([]).mapped('country_id'))` inside `_compute_display_name` | Searches the whole table to render each name, which runs on every dropdown render | `_read_group` on country, with `@ormcache`, or compute once outside the loop |
| P-14 | Med | `ce/addons/website/models/website_menu.py:137` | `search([])` of websites inside `create` loop | Bounded by number of websites; minor | `search` once outside the vals loop |
| P-15 | Med | `ce/addons/mail/models/mail_push.py:70` | `search_count([]) > 0` | Counts every row just to test emptiness | `search(limit=1)` |
| P-16 | Low | Other `search_count(...) > 0` (23 sites in CE, 13 in EE), e.g. `website/models/website.py:328`, `product/models/product_product.py:154`, `pos_session.py:314`, `mrp_report_bom_structure.py:194` | Existence test with a count | Planner cannot stop at first row | Replace with `search(domain, limit=1)` or `search_count(domain, limit=1)` |
| P-17 | Low | `ce/addons/website/models/website.py:1756` | `len(search(limit=1)) > 0` | Harmless, only style | `bool(...)` |
| P-18 | Low | `ce/addons/hr/models/hr_version.py:570`, `hr_employee.py:537` | `search` per record in compute | Per-employee queries on payroll-style batches | `_read_group`, grouped by employee |
| P-19 | Med | `ce/addons/l10n_my_edi/models/myinvois_document.py:843,859,963,1152`, `l10n_vn_edi_viettel/models/account_move.py:230` | `time.sleep(0.3 .. 1)` and `0.125*threshold` in EDI submission | Blocks a worker while sleeping. The code comments say it spreads API calls under a rate limit | Move to a cron or queue with a rate limiter. Acceptable in cron context |
| P-20 | Low | `ce/addons/auth_oauth/controllers/main.py:114`, `auth_signup/controllers/main.py:171`, `mail/controllers/discuss/public_page.py:85` | `cr.commit()` inside controllers | Deliberate (persist before redirect or error), but holds a connection until finished | By design; no action |
| P-21 | Med | `ee/account_accountant/models/res_company.py:91,127`, `ee/account_reports/models/account_return.py:193`, `account_generic_tax_report.py:214,306,413`, `ee/data_cleaning/models/data_merge_*.py` | `cr.execute` inside loops | One SQL per company, tax or record. Bounded for the company loops; data_cleaning loops scale with records | For data_cleaning, batch with `UNNEST` or `= ANY(%s)` |
| P-22 | Med | `ee/documents/models/documents_document.py:1183,1267` | recursive CTE `execute` in a loop | Heavy per folder tree on bulk move | Pass all ids in one query |
| P-23 | Med | `ce/addons/bus/models/bus.py:165` | one `SELECT notify(...)` per payload chunk | Bounded by payload size splitting, runs only when payloads are huge | None |
| P-24 | Low | `ee/web_studio/controllers/export_utils.py:56` | `search_count` in a controller | Studio export only | None |
| P-25 | Med | JS/XML: 59 JS files with `setInterval` (outside tests and lib), about 1,730 XML lines with `t-foreach` where `t-key` is not on the same line | Possible missing cleanup and missing keys | Leaks timers when components unmount; a missing `t-key` hurts OWL patching | Not triaged one by one. Many tags put `t-key` on a later line, so the count is an upper bound. Next step is an AST-based XML check |
| P-26 | Low | `ee/sign/.../editable_pdf_iframe_mixin.js:562` | `await` of RPC inside a `for` | Serial round trips | `Promise.all` or one batched call |

## 4. ORM and N+1

The main pattern is the compute that loops `for rec in self:` and calls `search` or `search_count` per record: P-01 to P-04, P-07, P-09 and P-18. The standard fix is one `_read_group` over `self.ids`, then a dict lookup. Watch for the related bug in P-03 and P-06, where the domain uses the whole recordset (`in session.ids`) while the loop assigns per record. That is both slow and potentially wrong on multi-record batches.

Existence checks (P-12, P-15, P-16, P-17) should use `limit=1`. `search_count([])` on a large table scans it.

Not every loop search is bad: loops over companies, websites, journals and warehouses are bounded (see section 8).

## 5. SQL and indexes

* `cr.execute` in loops: 27 in CE and 19 in EE. Of the CE hits, 13 are in `upgrades/` scripts that run once. Others are bounded (P-10, P-23). EE data_cleaning and documents (P-21, P-22) are the realistic ones.
* `cr.execute` with f-string or `%` formatting: 30 in CE, 19 in EE, 13 in core. These need a security review as well. None was confirmed as injectable in this pass; most format identifiers from constants.
* Index check on this DB: 259 foreign keys have no supporting index on the FK column. Examples: `ir_attachment.company_id`, `res_partner.user_id`, `state_id`, `country_id`, `industry_id`, and the `create_uid`/`write_uid` columns. This is Odoo's default (it does not index audit columns), so it is not a defect. It matters only if you filter or `ORDER BY` those columns on large tables. Add `index=True` on `res_partner.user_id` and `country_id` through a customer override if you report by salesperson or country.
* `pg_trgm` is installed. `ilike` search on large `name` fields benefits from `index='trigram'`.

## 6. Computes, stored fields and controllers

* 388 loop-search hits sit in compute functions. Most are in the modules listed in section 2. The confirmed High ones are P-01 to P-06.
* Controllers and routes: no `time.sleep` in HTTP request paths other than `iot_drivers` (not used here). The three `cr.commit()` calls in controllers (P-20) are deliberate. `bus/has_missed_notifications` was flagged but searches by primary key, so it is fine.
* `project/controllers/portal.py:398` uses `search_count(..., limit=1)` correctly.
* Non-stored computes used in domains without a `search=` method were not scanned in this pass (see roadmap).

## 7. Customer addons (`/opt/odoo/addons`)

| Addon | Location | Observation | Severity |
|---|---|---|---|
| `s3_filestore` | `models/ir_attachment.py:1058,1173` | Sync crons use `while True: search(limit=batch_size)` with a batch commit. Intentional batching. | OK |
| `s3_filestore` | `ir_attachment.py:1701,1744,2198` | SQL and `_read_group` run once per `IN_MAX` chunk, with `GROUP BY` in SQL. Good design. | OK |
| `s3_filestore` | about 25 `commit()` calls | All in cron/sync paths; none in a request path. | OK |
| `session_db` | `session_store.py` | One indexed `SELECT` per request by hash of sid. `INSERT ... ON CONFLICT ... WHERE IS DISTINCT FROM or older than 60 s` avoids a write on every request. A new connection is taken from the pool for each call, and `autocommit` is set. The cost is a second pool connection per request in addition to the ORM cursor; watch `db_maxconn`. | Low |
| `odoo_partner_scraper` | `odoo_partner_scrap.py:186` | `_categorize` does `search([])` on all tags for each scraped record. Tags are few; cache it per run if the volume grows. | Low |
| `odoo_partner_scraper` | `odoo_partner_scrap.py:247` | `_get_tags` does one `search` (and maybe `create`) per name. Batch with a single `search([('name','in',names)])`. | Low |
| `odoo_partner_scraper` | `odoo_partner_scrap_job.py:69,75,166,182` | `time.sleep` for HTTP retry back-off (2 s to 8 s). Runs in a cron/job, not in a user request. | Low |
| `button_action_queue` | `queue_button_action.py:120` | Per-item commit to isolate outcomes, by design. | OK |
| `command_palette_data_search` | `hooks.py:18-19` | A search per default model in `post_init_hook`; runs once at install. | OK |
| `eg_building_materials` | `seed_*.py` | Demo/seed loops with `create` and `search` per row; run once. If the seeds are large, use `create([vals,...])`. | Low |
| `chunk_upload`, `pos_elavon` | | No loop-ORM or other candidates found. | OK |

No customer-addon code was changed. The items above are low-risk and not worth the regression risk without a test run on real data.

## 8. Reviewed and acceptable ("won't fix / by design")

* `account/models/sequence_mixin.py:413`: a retry loop that avoids subtransactions (the code comments cite the PostgreSQL subtransaction problem).
* `bus/controllers/main.py:19`: `search_count` by primary key.
* `bus/models/bus.py:165`: one `NOTIFY` per payload chunk.
* The three controller `commit()` calls in `auth_oauth`, `auth_signup`, `mail` public page.
* Searches over companies, websites, journals, warehouses, taxes or payment providers: few rows.
* `upgrades/` scripts (13 `execute` calls in loops): run once at upgrade.
* `iot_drivers`: sleep and loops run on the IoT box.
* `project/controllers/portal.py:398`: uses `limit=1`.
* `.filtered(lambda ...)`: in-memory, fine except on very large recordsets.
* `l10n_my_edi` and `l10n_vn_edi_viettel` `sleep`: documented API rate limits (P-19), acceptable in a cron.
* External-call scan (section 11): `bus/websocket.py` and `bus/models/bus.py:320` sleeps run in the websocket/bus thread, not a request worker. `service/server.py` sleeps are process supervision. `ir_mail_server.py:500,502` set `SMTP_TIMEOUT = 60`. `l10n_be_hr_payroll/models/utils.py` passes `timeout=10` and `banner_timeout=5` to paramiko (the AST scan flagged it only because the call is `connect(...)`, not `SSHClient(...)`). `ksef_api_service.py:57` sets the timeout with `kwargs.setdefault`. `auth_timeout` `session.get` is a dict lookup, not HTTP. `urllib.parse.*` hits are string helpers.
* `pos_elavon` sync card call, S3 filestore boto3 config and `session_db` pool use are by design (details and caveats in section 11.3).

## 9. Prioritised roadmap

Upstream code under `/opt/odoo/ce` and `/opt/odoo/ee` must not be edited. Deliver fixes as an override in a customer addon (`_inherit` plus a replaced compute) or as a report to Odoo support or a patch submitted upstream.

1. **Before installing a module on a real DB**, load-test the compute paths that are High here (P-01 to P-06) with a realistic volume (for example 100k products, 50k pickings). Profile with `--dev=profile` or `pg_stat_statements` (install the extension in a safe window; it needs a Postgres restart, which is done through `cicdoo restart`, not by hand).
2. Add overrides for the cheapest fixes first: P-12, P-13, P-15, P-16 (`limit=1`), then P-02, P-03 and P-06 (`_read_group`).
3. Add `index=True` through an override for any FK or date you filter on in your own reports (section 5).
4. Triage the remaining raw counts per module as it is installed. For each installed module, rerun `scan2.py` and review only the hits in compute, controller and cron paths.
5. Finish the front end review (P-25) with a real parser: XML `t-foreach` without `t-key` across an element, and `setInterval` without `clearInterval` in `onWillUnmount`/`useExternalListener`.
6. Customer addons: batch the `_get_tags` lookup in `odoo_partner_scraper` when volume grows, and monitor `db_maxconn` for `session_db`.
7. Re-run this scan after each Odoo update.
8. **External calls (section 11), in order:** (a) before installing `payment_*`, `delivery_*`, `social_*`, `website` or `l10n_*` EDI modules, review P-27 to P-43 and add `timeout=(connect, read)` through an override or a patch to Odoo; (b) P-27 and P-29 first, because `web_unsplash` and `html_editor` are installed here; (c) give `odoo_partner_scraper` a time budget per cron tick and commit after each detail page (P-46); (d) lower the S3 request-path `read_timeout` and `max_retries` (P-45); (e) raise `workers` (or run the POS terminal calls on a separate pool) before going live with `pos_elavon` (P-44); (f) set `mail_notify_force_send = False` where mail volume is high (P-42).

## 10. Verification performed

* Opened and read the surrounding code for P-01, P-02, P-03, P-04, P-05, P-06, P-07, P-08, P-13, P-14, P-15, P-17, P-20, P-23, `sequence_mixin.py`, `bus/controllers/main.py`, `project/controllers/portal.py` and the customer addon sites. This is well over 10% of the High findings. One flagged site (`bus/controllers/main.py:19`) was a false positive, and `project/controllers/portal.py:398` is already correct.
* The other entries (P-09, P-11, P-12, P-16, P-18, P-19, P-21, P-22, P-24 to P-26) were identified from the scan output and the matching source line only. They were not read in full or timed, so treat them as likely, not confirmed.
* No customer addon changed, so no restart was needed.
* `git status` shows changes only under `/opt/odoo/addons`.
* Section 11 verification: see 11.6.

## 11. External calls and blocking operations

Nature: **static analysis, no runtime profiling.** I made **no external requests** (no HTTP, SMTP, S3 or socket call) while producing this section. Timeouts below are read from source, not measured.

### 11.1 Method

* `/tmp/extscan/ext.py` (not committed) parses every `.py` file in `ce`, `ee` and the 8 customer addons with `ast`, skipping `tests/`, `migrations/`, `upgrades/`, `demo/`, `static/`, `iot_drivers/` and `test_*`. It detects `requests.*` and session calls, `urlopen`, `http.client`, `smtplib`, `imaplib`/`poplib`, `socket`, `subprocess`, `boto3`, `paramiko`, `ftplib`, `ldap`, and `time.sleep`. It records the `timeout=` keyword if present and classifies the enclosing function.
* **Reachability classes** (from decorators, file path and function name only; the scan does not follow callers):
  * **controller**: `@http.route` or a file under `controllers/`. Worst case: the worker is held for the whole call.
  * **compute / onchange / ORM override / button**: blocks the user, and holds the request transaction and any row locks taken so far.
  * **cron**: lower risk, but it can exceed `limit_time_real_cron` and, with `max_cron_threads = 1`, it delays every other cron.
  * **mail**: `ir.mail_server` and mail queue, checked separately.
  * **method**: a helper whose caller was not resolved (about 75% of hits). These are *likely*, not confirmed, until the caller is read.
* Excluded as offline or test-only: `iot_drivers`, `iot_handlers`, `setup/`, `doc/`, tests, migrations. After removing `urllib.parse` string helpers and `session.get` dict lookups, the scan counted:

| | ce | ee | customer |
|---|---|---|---|
| call sites (network, subprocess, sleep) | 175 | 211 | 8 |
| network call sites | 145 | 208 | 4 |
| network sites with no visible `timeout=` | 13 | 18 | 1 |
| `time.sleep` | 20 | 3 | 4 |
| `subprocess` | 10 | 0 | 0 |
| network sites in controllers or controller helpers | 17 | 19 | 0 |
| in compute / onchange | 1 | 6 | 0 |
| in button actions | 5 | 8 | 0 |
| in cron | 1 | 1 | 0 |

"No visible `timeout=`" is an upper bound: a timeout passed through `**kwargs` or set with `setdefault` is invisible to the scan (for example `l10n_pl_edi/tools/ksef_api_service.py:57` and `l10n_es_edi_tbai_document.py:205`). A retry loop with `sleep` is flagged separately.

### 11.2 What would block on this instance

From `/opt/odoo/odoo.conf`:

* `workers = 2`: two HTTP worker processes. **Two simultaneous slow external calls stop all non-gevent HTTP traffic.** `gevent_port = 8072` serves only the bus/websocket.
* `limit_time_real = 240`, `limit_time_cpu = 120`: a request is killed at 240 s of wall time. Any call with a longer timeout, or a retry loop that adds up to more than 240 s, ends in a killed worker, not a clean timeout error.
* `limit_time_real_cron = 1800`, `max_cron_threads = 1`: one cron thread, killed at 30 min. A slow cron delays all others.
* `db_maxconn = 8`: connection pool per process. Each worker holds one cursor per request; code that opens an extra cursor (`session_db`, `pos_elavon` token refresh, `s3_filestore` post-commit delete) uses a second one. With 2 workers this is 4 of 8, so fine today.
* Only 20 modules are installed. `html_editor` and `web_unsplash` are installed, so P-27 and P-29 are live on this instance. **None of the 8 customer addons is installed** (psql check of `ir_module_module`), so section 11.3 is about code that is not running here yet.
* Log check: `tail -n 200 /var/log/odoo/odoo.log` shows only `Force killing odoo-bin process` and `Directory does not exist: /opt/odoo/submodules` and `/opt/odoo/common` warnings from the restart at 14:45:30. No timeout, connection-refused or slow-request line. This is expected: nothing here calls out.

### 11.3 Findings (P-27 onward)

Severity: **High** = synchronous external call in an interactive request, compute or controller path with no timeout or a long one. **Medium** = call held inside a DB transaction, call in a compute/button with a bounded timeout, or a cron that can exceed the cron limit. **Low** = bounded, deliberate rate-limit sleeps.
Status: **confirmed** = I read the surrounding code. **likely** = from scan output and the matching lines only.

| ID | Sev | Location | Call | Timeout | Reachability | Why it blocks | Suggested fix | Status |
|---|---|---|---|---|---|---|---|---|
| P-27 | High | `ce/addons/web_unsplash/controllers/main.py:37,88,139` | `requests.get` (api.unsplash.com, images.unsplash.com) | none | controller (`fetch_unsplash_images`, `save_unsplash_url`, a GET per image inside a loop) | Worker held until the TCP stack gives up, then `limit_time_real` (240 s) kills it. `workers = 2`. **Module installed here.** | Override with `timeout=(3.05, 10)`; fetch images in one bounded loop with an overall deadline | confirmed |
| P-28 | High | `ce/addons/website/controllers/main.py:848` (`seo_suggest`) | `requests.get('http://google.com/complete/search')` | none | controller | Each SEO keyword keystroke can hold a worker; plain `http://`, only `OSError` is caught | `timeout=(3.05, 5)`, plus a client-side debounce | confirmed |
| P-29 | High | `ce/addons/html_editor/controllers/main.py:526,532` (`save_library_media`) | `requests.post` then `requests.get` per media | none | controller | N media means N+1 serial downloads, each unbounded, and the files are written in the same request. **Module installed here.** | `timeout=(3.05, 15)`; cap the number of media per call; move bulk downloads to a cron or queue | confirmed |
| P-30 | High | `ce/addons/base_geolocalize/models/base_geocoder.py:95,157` | `requests.get` (OpenStreetMap, Google Maps) | none | method, called from partner geolocate action and batch geocoding | A rate-limited or hanging geocoder blocks a worker, and batch geocoding repeats it per partner while the transaction is open | `timeout=(3.05, 10)`; batch through a cron | likely |
| P-31 | High | `ee/social_facebook/models/social_stream_post.py:83,153`; `social_youtube/.../social_stream_post.py:62,108`; `social_instagram/.../social_stream_post.py:106`; `social_instagram/controllers/main.py:97` | `requests.get/put/delete` | none (the sibling `requests.post` at `social_stream_post.py:151` has `timeout=5`) | method / button (comment, like, delete) and a controller helper | User clicks wait on Meta/Google; the mix of bounded and unbounded calls in one file shows the omission is accidental | Add `timeout=(3.05, 5)` everywhere | confirmed (facebook), likely (others) |
| P-32 | Med | `ee/social_facebook/models/social_account.py:53,126`; `social_linkedin/models/social_account.py:103`; `social_instagram/models/social_account.py:50,118` | `requests.get`, 3 or more per account | 5 s | compute (`_compute_statistics*`) | A compute that makes several HTTP calls per account runs on every form or kanban read; 5 s each, per account, serial | Store the statistics and refresh from a cron; compute only reads stored values | confirmed (facebook), likely (others) |
| P-33 | High | `ee/delivery_usps/models/usps_request.py:135,267,307`; `ee/delivery_easypost/models/easypost_request.py:31,33`; `ee/delivery_easypost/tools/main.py:41` | `requests.get/post` | none | method, called from shipping-rate lookup and label generation on sale order and picking buttons | A carrier rate request on a sale order blocks the salesperson and the worker; rates are fetched on every "Add shipping" | `timeout=(3.05, 15)`; cache rates per order lines; circuit breaker after N failures | likely (lines read, callers not traced) |
| P-34 | High | `ee/l10n_uk_reports/models/hmrc_vat_obligation.py:78,228`; `hmrc_service.py:80` | `requests.get/post/request` | none | button (`action_submit_vat_return`) | VAT submission blocks the worker; a hang gives the user a 240 s kill and an unknown submission state | `timeout=(3.05, 30)`; record the attempt before the call and reconcile after | confirmed (:228) |
| P-35 | High | `ee/l10n_be_intervat/controllers/main.py:77` | `requests.post` (OAuth token) | none | controller (`callback`) | OAuth callback holds a worker while the token endpoint answers | `timeout=(3.05, 10)` | confirmed |
| P-36 | High | `ee/l10n_de_pos_cert/models/res_company.py:57,98` | `requests.post` (Fiskaly auth) | **300 s** | method on the POS path | The timeout is longer than `limit_time_real` (240 s), so the worker is killed before `requests` raises | Cap at `(3.05, 30)`; refresh the token from a cron | likely |
| P-37 | Med | `ce/odoo/addons/base/models/ir_actions_report.py:50,500`; `98,131` | `subprocess.run` wkhtmltopdf/wkhtmltoimage (and `Popen` for version checks) | none | report rendering (button or controller) | A stuck wkhtmltopdf (for example one waiting for a remote asset) holds the worker until `limit_time_real`; PDF rendering is already CPU-heavy | Pass `timeout=` to `subprocess.run` through an override; set `report.url` to a local URL so it needs no outbound fetch | confirmed (:50) |
| P-38 | Med | `ce/addons/auth_ldap/models/res_company_ldap.py:108` | `ldap.initialize` and a bind | none (no `OPT_NETWORK_TIMEOUT`) | login path (`_connect`) | An unreachable LDAP server blocks every login that tries LDAP. Not installed here | `connection.set_option(ldap.OPT_NETWORK_TIMEOUT, 5)` in an override | confirmed |
| P-39 | Med | `ee/hr_expense_extract/models/hr_expense.py:198` | `time.sleep(1)` x up to 10, each followed by `_check_ocr_status()` (HTTP) | inherited | callback on mobile upload | Polls inside the request: up to 10 s of sleep plus 10 HTTP calls, with the transaction open | Return at once and let the existing cron or a client poll complete the check | confirmed |
| P-40 | Med | `ce/addons/l10n_hu_edi/wizard/l10n_hu_edi_cancellation.py:38`; `l10n_hu_edi/models/account_move_send.py:86`; `l10n_pl_edi/models/account_move_send.py:112`; `l10n_pl_edi/tools/ksef_api_service.py:327` | `time.sleep` between status polls | n/a | button / send wizard | Sleeps while the user waits and the worker is held | Poll from a cron, show "pending" | likely |
| P-41 | Med | `ee/sale_shopee/utils.py:137` (and `sale_amazon/utils.py:95,161,163,310,357` with 60 s) | `requests.request` | none (Shopee); 60 s (Amazon) | method, called from sync crons and from buttons | Shopee call is unbounded. Amazon's 60 s is bounded but, in a cron loop over orders, adds up | Add `timeout=(3.05, 30)` in Shopee's helper | likely |
| P-42 | Med | `ce/addons/mail/models/mail_thread.py:3405` (`force_send=True, send_after_commit=True`); `ce/odoo/addons/base/models/ir_mail_server.py:45,500,502` | `smtplib.SMTP` / `SMTP_SSL` | `SMTP_TIMEOUT = 60` | mail: `message_notify` and `_notify_thread` send directly after commit when fewer than 50 recipients (`mail_notify_force_send`) | The 60 s timeout is per socket operation (connect, EHLO, DATA), so a slow server can exceed 60 s in total, inside the posting user's request. Not installed here | Set `mail.mail_notify_force_send` / `mail.force_send` off for high volume so mail goes through the queue cron; use an async relay | likely |
| P-43 | Low | `ee/l10n_ec_edi_stock/models/stock_picking.py:499`; `ee/delivery_starshipit/models/delivery_carrier.py:299` (1 s); `ce/addons/l10n_my_edi/...:1152` (see P-19) | `sleep(1)` per record | n/a | cron | Deliberate rate-limit sleeps; bounded by the batch the cron processes. Fine unless the batch is unbounded | Cap the batch size or use a time budget | confirmed (starshipit), likely (ec) |

Not listed as findings: call sites that set the timeout through `kwargs` (see 11.1), and no-timeout hits that are false positives or outside the web flow (see section 8). The 31 no-timeout sites are the upper bound; the rows above cover the ones I judged real.

### 11.4 Customer addons

Every customer addon was read at the cited lines. All timings are from source.

| ID | Sev | Location | Observation | Suggested fix | Status |
|---|---|---|---|---|---|
| P-44 | High (by design) | `pos_elavon/models/elavon_request.py:124,153`; `pos_elavon/models/pos_payment_method.py:154-176` | `requests.post` for the token has `timeout=30` (:124). `request()` uses `DEFAULT_TIMEOUT = 120` (:18), chosen to be above the terminal's own 115 s. `elavon_send_payment` calls `post_message` **synchronously**, so a card sale holds a worker and its request cursor for up to 120 s. The 401 retry can repeat the token request and the call, so the theoretical worst case is 30 + 120 + 30 + 120 = 300 s, above `limit_time_real`. `get_token` also takes `SELECT ... FOR UPDATE` on the payment method row in its own cursor and keeps it during the 30 s token POST, so concurrent token refreshes on the same method queue behind it (this is deliberate: it stops duplicate token requests, which Elavon blocks by IP). **With `workers = 2`, two simultaneous card payments occupy every HTTP worker for up to 2 minutes.** The timeouts are set correctly. It is the design (synchronous terminal response) that blocks. The call is reached as a POS ORM method; the JS caller was not traced. | Raise `workers` (and the worker count per POS terminal) before go-live. Use a separate `/pos/...` worker pool or gevent for terminal calls. Keep the token lock, but release it before the HTTP call by writing a "refreshing" marker, or lower the token timeout to `(3.05, 10)`. Consider Elavon's asynchronous `responseChannelType` plus polling | confirmed (code), likely (caller path) |
| P-45 | Med | `s3_filestore/models/ir_attachment.py:289-292` (`BotoConfig`), `2159-2175` (`_file_read`), `2283-2302` (`_file_write`), `2305-2355` (`_file_delete`) | Boto config is set: `connect_timeout` 10, `read_timeout` 60, `retries = {'max_attempts': 5, 'mode': 'standard'}`, all overridable by system parameters. Worst case on a hung endpoint is 5 x (10 + 60) = 350 s, above `limit_time_real`, so a worker is killed before boto gives up. `_file_read` makes **one S3 GET per call, with no local cache**, for any attachment whose data is read through `raw`/`datas` (report rendering, mail attachments, resize, export). Web downloads avoid it: `S3RedirectStream` redirects the browser to S3 or a presigned URL, and `generate_presigned_url` is local signing with no network call. `_file_write` runs `upload_fileobj` **inside the request transaction**: the attachment row is locked and a connection is held during the upload, and a rollback leaves an orphan object (the reconcile cron reports it). `_file_delete` is deferred correctly to `postcommit` (:2350), which opens a fresh cursor and runs after the commit, so it holds no lock but still adds its S3 latency to the end of the request. `_get_s3_bucket` caches the bucket per cursor, so it costs a session build per request, not per attachment. | Use a shorter request-path `Config` (`read_timeout` 20, `max_attempts` 3 gives 3 x 30 = 90 s). Keep the long values for the sync crons. Add a small per-request cache for repeated `_file_read` of the same key. Upload after commit for large files, or accept the orphan risk and keep the reconcile cron | confirmed |
| P-46 | Med | `odoo_partner_scraper/models/odoo_partner_scrap_job.py:66,69,75,117-132,134-190` | `_http_get` uses `timeout=20` (:66) and 3 attempts with `sleep(2 ** (attempt + 1))` on 429/5xx (2, 4, 8 s; :69) and `sleep(2 ** attempt)` on network errors (1, 2, 4 s; :75). `_process_tick` does up to 5 list pages and 30 detail pages per tick, each followed by `sleep(delay)` (default 1 s; :166, :182). Normal tick: about 35 requests plus 35 s of sleep, roughly 1 to 2 minutes. **Worst case: 35 x (3 x 20 + 14 + 1) = about 2,600 s, above `limit_time_real_cron = 1800`.** The cron would be killed mid-tick. List pages commit after each page, but the detail loop writes `created_count`, `failed_count` and `pending_urls` and commits only at the end, so the job row stays locked for the whole detail phase (a UI write such as `action_cancel` on the job waits for it). With `max_cron_threads = 1` it also delays every other cron. **It runs only in a cron:** `_process_tick` is called once, from `_cron_process_queue` (:122); `action_start`, `action_scrape_now` and `action_resume` only create or flip the job and call `_trigger_cron()` (:93,:103); there is no thread and no route. It does not block a web worker. | Add a deadline (`time.monotonic()`, for example 600 s per tick) and stop the loop when it is reached. Commit after each detail page. Add jitter to the back-off. Honour `Retry-After`. Open a circuit breaker after 3 consecutive failures | confirmed |
| P-47 | Low | `session_db/session_store.py:70-80,86,104` | One extra DB cursor per request (`sql_db.db_connect(dbname).cursor()`, autocommit) for the session `SELECT`, plus an `INSERT ... ON CONFLICT` at most once per 60 s. No external call. Pool use: workers x 2 = 4 of `db_maxconn = 8` today. If `workers` grows beyond 4 with the same `db_maxconn`, the pool can run out, because each request holds the ORM cursor and the session cursor together. | Keep `db_maxconn >= 2 x workers + cron threads + 2`; monitor `pg_stat_activity` | confirmed |
| P-48 | OK | `chunk_upload`, `button_action_queue`, `command_palette_data_search`, `eg_building_materials` | No HTTP, SMTP, socket, subprocess, S3 or sleep calls (scan found none, and a grep for `requests`, `urllib`, `socket`, `subprocess`, `sleep`, `boto`, `smtplib` found only `employee_requests` field names in `eg_building_materials/models/seed_hr.py`). `chunk_upload` has 4 routes that touch the DB and filesystem only. `button_action_queue` already runs the slow action in a queue, which is the pattern recommended for P-34, P-39, P-40. | None | confirmed (grep and scan); the full code of these four was not re-read for this section |

### 11.5 Suggested fixes (used above)

* Always set `timeout=(connect, read)`, for example `(3.05, 10)`. A bare `timeout=30` applies to each phase and not to the total.
* Move the call to a cron job or a queue (`queue_job` style, or the existing `button_action_queue`).
* Commit or release locks before a slow call (for example write a "pending" marker, commit, call, then write the result).
* Use a bounded retry with jitter, and honour `Retry-After`.
* Add a circuit breaker so that a dead endpoint costs one timeout per minute, not one per request.
* Use async mail sending (queue cron) for high volume.
* For boto3: `Config(connect_timeout, read_timeout, retries={'max_attempts': n, 'mode': 'standard'})`, with a shorter config on the request path than in crons.
* Upstream code stays unmodified. Fixes go in as overrides in a customer addon (`_inherit` plus a patched method) or as a report to Odoo support.

### 11.6 Verification

* Opened and read the code around P-27, P-28, P-29, P-30, P-31 (facebook), P-32 (facebook), P-34 (:228), P-35, P-37, P-38, P-39, P-43 (starshipit), P-44, P-45, P-46, P-47, and the helper functions behind them. That is 12 of the 17 upstream rows (7 of the 9 High rows: P-27, P-28, P-29, P-30, P-31, P-34, P-35), and every customer-addon hit. Rows marked *likely* (P-30 callers, P-31 non-facebook, P-33, P-36, P-40, P-41, P-42, P-43 ec) come from scan output and the matching source lines only.
* Re-opened the cited `path:line` entries of the confirmed rows with `sed -n`: `elavon_request.py:18,124`, `ir_attachment.py:289-292,2159,2297,2350`, `website/controllers/main.py:848`, `web_unsplash/controllers/main.py:88,139` and `html_editor/controllers/main.py:526,532` all match.
* Findings that I dropped after reading: `l10n_be_hr_payroll/models/utils.py` (paramiko `timeout=10`, `banner_timeout=5` are set), `auth_timeout/models/ir_http.py` (dict `.get`), `ksef_api_service.py:57` (timeout set with `setdefault`).
* Not verified: caller chains for the *likely* rows, the POS JS path that calls `elavon_send_payment`, and real latencies. No runtime profiling was done.
* No code changed, so no `cicdoo restart` was needed. `git status` and `git diff --stat` show only `docs/PERFORMANCE_REPORT.md` under `/opt/odoo/addons`.
