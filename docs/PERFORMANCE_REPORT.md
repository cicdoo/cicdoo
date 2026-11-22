# Odoo 19.0 CE/EE performance & design scan

Scope: `/opt/odoo/ce` (`addons/`, `odoo/addons/` and the `odoo/` framework) and `/opt/odoo/ee`. This is a **generic upstream report**: it contains no instance data and does not depend on which modules are installed anywhere.
Date: 2026-11-22. Nature: **static analysis only** (AST and grep). Upstream code was not modified.

## 1. Executive summary

* A Python `ast` scan covered **1,464 module units** (646 in `ce/addons`, 24 in `ce/odoo/addons`, the `ce/odoo` framework as one unit, 793 in `ee`). 1,403 were scanned; the rest are test modules or the IoT box image (section 12.1). The per-module table, with a rating for every module, is **section 12**. Candidates are not defects: only some of the findings listed (P-01 to P-43, P-49 to P-73) were opened and read by hand; sections 10, 11.6 and 12.7 say which.
* The confirmed upstream issues are mostly **per-record queries inside `_compute_*` methods** (N+1), **un-limited `search([])`**, and **`search_count(...) > 0` existence checks**. Each is small on its own. They matter on large tables or on multi-record reads (list views, exports, imports, mass actions).
* Module ratings: **10 High, 50 Medium, 501 Low, 842 Clean**, 61 not scanned. The High modules are `account`, `stock`, `mrp`, `point_of_sale`, `mail`, `website`, `website_slides`, `web_studio`, `base` and the `ce/odoo` framework. For the framework and `base`, "High" is a volume effect (schema and module-loading loops, chunked by `IN_MAX`), not a defect (12.6).
* **External calls (section 11).** About 363 network call sites in `ce`/`ee`. **26 have no visible `timeout=`** (9 in `ce`, 17 in `ee`; some pass it through `**kwargs`, so this is an upper bound). 36 network sites sit in controllers or controller helpers.
* The scan is static. No query was timed, so severity reflects code path, data scaling and a typical deployment.

## 2. Methodology and limits

1. `scan.py` and `scan2.py` (not committed) walk every `.py` file outside `tests/`, `migrations/`, `demo/`, `iot_drivers/` and `test_*`. They flag ORM calls inside `for`/`while`/comprehensions, `cr.execute` in loops or with string formatting, `search([])` without `limit`, `search_count(...) cmp`, `len(search(...))`, `.commit()` and `time.sleep`. `scan2.py` then restricts to `_compute*`, `@api.depends`, onchange, `@route`, controller and `_cron*` functions.
2. Grep scans over JS/XML for `setInterval`, `t-foreach` without `t-key`, and RPC awaits inside `for`.
3. Hand review of the sites listed in sections 3, 11 and 12, then ranking by frequency, data size and whether the path is interactive.
4. External-call scan (section 11): `ext.py` (not committed), an AST walk over `ce` and `ee`, skipping `tests/`, `migrations/`, `upgrades/`, `demo/`, `static/`, `iot_drivers/` and `test_*`.
5. **Module-by-module scan (section 12):** `modscan.py` (not committed) makes one AST pass per module over `ce/addons`, `ce/odoo/addons`, `ce/odoo` and `ee`, tags each hit by reachability (compute/depends, onchange, `@route` or controller file, cron, wizard, helper) and writes counts per module. A grep pass over each module's `static/` finds JS and XML patterns. `rate.py` turns the counts into a rating, and `gen.py` produces the tables, so no number in section 12 is typed by hand.

Limits:
* **No runtime profiling and no instance data.** Row counts, call frequency and real latencies are not known. Severity is a judgement from the code path.
* The AST scan treats the body of a `for`/`while`/comprehension (and lambdas) as "inside the loop". The iterable of a `for` and the first iterable of a comprehension are not counted. Many remaining hits are still false positives (a loop over companies, a loop over a fixed dict, a wizard with one record). That is why raw counts are far above confirmed findings.
* `browse` in a loop is counted separately and is not an ORM query. `re.search` is excluded.
* The counts of `.filtered(lambda` (about 2,800 in CE and 2,100 in EE) are not a finding: they are in-memory operations. They only matter on very large recordsets.
* **Not done:** a check that `Many2one`/`One2many`/`Char` fields used in domains carry `index=True`, a check of `ir.rule` sub-selects and `ir.model.access`, and an analysis of `<field>` limits and `domain` attributes in list views. These need the loaded registry or a view parser and are listed as open items in section 9.

### Raw AST counts (candidates, not defects; tests, migrations, upgrades, demo and static excluded)

All numbers are produced by the scanner from the per-module JSON. The last column is the sum. "Interactive" = compute, depends, onchange, `@route` or controller file. Wizard computes run on one transient record and are counted separately.

| Pattern | ce/addons | ce/odoo/addons | ce/odoo (framework) | ee | total |
|---|---|---|---|---|---|
| ORM call in loop/comprehension/lambda (`search`, `search_count`, `_read_group`, `read_group`, `search_read`, `name_search`, `read`) | 504 | 33 | 7 | 470 | 1,014 |
| &nbsp;&nbsp;of which `search` | 374 | 25 | 7 | 392 | 798 |
| &nbsp;&nbsp;of which `search_count` | 87 | 7 | 0 | 48 | 142 |
| &nbsp;&nbsp;of which `_read_group` / `read_group` | 30 | 0 | 0 | 19 | 49 |
| &nbsp;&nbsp;reachability: interactive | 147 | 8 | 0 | 113 | 268 |
| &nbsp;&nbsp;reachability: wizard compute/onchange | 38 | 0 | 0 | 63 | 101 |
| &nbsp;&nbsp;reachability: cron | 5 | 0 | 0 | 8 | 13 |
| &nbsp;&nbsp;reachability: other helper | 314 | 25 | 7 | 286 | 632 |
| `browse` in loop (no query by itself) | 454 | 45 | 59 | 281 | 839 |
| `search([])` with no `limit` | 137 | 9 | 3 | 107 | 256 |
| `search(...)` with no `limit` in compute/route/controller/cron/onchange code (mostly legitimate, counted only) | 447 | 11 | 0 | 395 | 853 |
| `search_count(...)` compared to a value | 14 | 5 | 0 | 7 | 26 |
| `len(search(...))` | 1 | 0 | 0 | 0 | 1 |
| `cr.execute` in loop | 22 | 23 | 29 | 19 | 93 |
| `cr.execute` built with f-string / `%` / `.format` | 26 | 6 | 7 | 23 | 62 |
| `.commit()` | 109 | 14 | 11 | 94 | 228 |
| `time.sleep` | 13 | 0 | 7 | 13 | 33 |
| write/create/unlink in loop (batchable) | 680 | 49 | 22 | 712 | 1,463 |
| `sudo()` in loop | 643 | 35 | 6 | 474 | 1,158 |
| `flush_*` / `invalidate_*` in loop | 19 | 1 | 8 | 11 | 39 |
| stored compute whose `@api.depends` has a dotted path | 342 | 6 | 0 | 250 | 598 |
| stored compute with 8 or more `@api.depends` terms | 37 | 0 | 0 | 8 | 45 |
| `_order` on a non-stored computed field in the same class | 2 | 0 | 0 | 0 | 2 |
| network call with no visible `timeout=` (section 11) | 9 | 4 | 4 | 17 | 34 |
| JS `setInterval` (outside tests and lib) | 43 | 0 | 0 | 21 | 64 |
| JS `await` of an RPC inside a `for` loop | 1 | 0 | 0 | 2 | 3 |
| JS `onWillStart` with two or more serial RPCs | 1 | 0 | 0 | 4 | 5 |
| JS `searchRead`/`webSearchRead` call without `limit` | 59 | 0 | 0 | 47 | 106 |
| XML `t-foreach` tag without `t-key` on the same tag | 18 | 0 | 0 | 22 | 40 |

Of the 1,014 loop ORM calls, **268** sit directly in interactive paths (compute, depends, onchange, `@route`, controller files), 101 in wizards, 13 in `_cron*` and 632 in other helpers whose caller is not resolved. Modules with the most interactive hits are listed in 12.3 (sorted by score in 12.4).

## 3. Findings table (hand-reviewed)

Severity: High = interactive or multi-record path on a table that grows; Medium = bounded or less frequent; Low = minor.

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

The main pattern is the compute that loops `for rec in self:` and calls `search` or `search_count` per record: P-01 to P-04, P-07, P-09, P-18 and, in section 12, P-49 to P-62. The standard fix is one `_read_group` over `self.ids`, then a dict lookup. Watch for the related bug in P-03 and P-06, where the domain uses the whole recordset (`in session.ids`) while the loop assigns per record. That is both slow and potentially wrong on multi-record batches.

Existence checks (P-12, P-15, P-16, P-17) should use `limit=1`. `search_count([])` on a large table scans it.

Not every loop search is bad: loops over companies, websites, journals and warehouses are bounded (see 12.6 and section 8).

## 5. SQL and indexes

* `cr.execute` in loops: 93 hits (29 in the framework, 23 in `ce/odoo/addons`, 22 in `ce/addons`, 19 in `ee`). The framework hits are schema, translation and module-loading loops that run at install or upgrade and chunk by `IN_MAX`. Others are bounded (P-10, P-23). EE data_cleaning and documents (P-21, P-22) are the realistic ones.
* `cr.execute` with f-string or `%` formatting: 62 hits. These need a security review as well. None was confirmed as injectable in this pass; most format identifiers from constants.
* Foreign keys: Odoo does not index `create_uid`/`write_uid` and most many2one columns by default. That is not a defect. It matters only when you filter or `ORDER BY` such a column on a large table. Add `index=True` (or `index="btree_not_null"`) through an override on the fields you filter or group by in reports.
* If the `pg_trgm` extension is available in the target database, `ilike` search on large `name` fields benefits from `index="trigram"`.

## 6. Computes, stored fields and controllers

* 268 loop-ORM hits sit in interactive paths, mostly computes. The confirmed High ones are P-01 to P-06, P-49 and P-50.
* Controllers and routes: no `time.sleep` in HTTP request paths other than `iot_drivers` (excluded). The three `cr.commit()` calls in controllers (P-20) are deliberate. `bus/has_missed_notifications` was flagged but searches by primary key, so it is fine.
* `project/controllers/portal.py:398` uses `search_count(..., limit=1)` correctly.
* Non-stored computes used in domains without a `search=` method were not scanned. `_order` on a non-stored compute was (12.6).

## 7. Removed

This section was specific to one deployment and is not part of the generic scope. The number is kept so that section numbers and links stay valid. IDs P-44 to P-48 are retired and not reused.

## 8. Reviewed and acceptable ("won't fix / by design")

* `account/models/sequence_mixin.py:413`: a retry loop that avoids subtransactions (the code comments cite the PostgreSQL subtransaction problem).
* `bus/controllers/main.py:19`: `search_count` by primary key.
* `bus/models/bus.py:165`: one `NOTIFY` per payload chunk.
* The three controller `commit()` calls in `auth_oauth`, `auth_signup`, `mail` public page.
* Searches over companies, websites, journals, warehouses, taxes or payment providers: few rows.
* `upgrades/` scripts: run once at upgrade (excluded from the scan).
* `iot_drivers`: sleep and loops run on the IoT box.
* `project/controllers/portal.py:398`: uses `limit=1`.
* `.filtered(lambda ...)`: in-memory, fine except on very large recordsets.
* `l10n_my_edi` and `l10n_vn_edi_viettel` `sleep`: documented API rate limits (P-19), acceptable in a cron.
* External-call scan (section 11): `bus/websocket.py` and `bus/models/bus.py:320` sleeps run in the websocket/bus thread, not a request worker. `service/server.py` sleeps are process supervision. `ir_mail_server.py:500,502` set `SMTP_TIMEOUT = 60`. `l10n_be_hr_payroll/models/utils.py` passes `timeout=10` and `banner_timeout=5` to paramiko (the AST scan flagged it only because the call is `connect(...)`, not `SSHClient(...)`). `ksef_api_service.py:57` sets the timeout with `kwargs.setdefault`. `auth_timeout` `session.get` is a dict lookup, not HTTP. `urllib.parse.*` hits are string helpers.
* More cases are listed in 12.6.

## 9. Prioritised roadmap

Upstream code under `/opt/odoo/ce` and `/opt/odoo/ee` must not be edited. Deliver fixes as an override in a custom addon (`_inherit` plus a replaced compute), as a report to Odoo support, or as a patch submitted upstream.

1. **Before using a module on a real database**, load-test the compute paths that are High here (P-01 to P-06, P-49, P-50) with a realistic volume (for example 100k products, 50k pickings). Profile with `--dev=profile` or `pg_stat_statements`.
2. Add overrides for the cheapest fixes first: P-12, P-13, P-15, P-16 (`limit=1`), then P-02, P-03, P-06, P-49 and P-50 (`_read_group` or a hoisted search).
3. Add `index=True` through an override for any FK or date you filter on in your own reports (section 5).
4. Re-run the scans after each upgrade, and review only the hits in compute, controller and cron paths.
5. Finish the front end review (P-25) with a real parser: XML `t-foreach` without `t-key` across an element, and `setInterval` without `clearInterval` in `onWillUnmount`/`useExternalListener`.
6. Re-run this scan after each Odoo update.
7. **External calls (section 11), in order:** (a) controller rows first: P-27, P-28, P-29, P-31 (Instagram controller), P-35; add `timeout=(connect, read)` through an override or a patch to Odoo; (b) button and compute rows P-32, P-34, P-37, P-39; (c) review the remaining P-30 to P-43 before enabling `payment_*`, `delivery_*`, `social_*` or `l10n_*` EDI modules; (d) set `mail_notify_force_send = False` where mail volume is high (P-42).
8. **High-risk modules from section 12:** work through the 12.4 list in score order, starting with `account`, `stock`, `mrp`, `mail` and `point_of_sale`, and apply the shared fixes of 12.5.
9. Open checks listed in the limits of section 2: field indexes used in domains, `ir.rule` sub-selects, view `limit`/`domain`.

## 10. Verification performed

* Opened and read the surrounding code for P-01, P-02, P-03, P-04, P-05, P-06, P-07, P-08, P-13, P-14, P-15, P-17, P-20, P-23, `sequence_mixin.py`, `bus/controllers/main.py` and `project/controllers/portal.py`. This is well over 10% of the High findings. One flagged site (`bus/controllers/main.py:19`) was a false positive, and `project/controllers/portal.py:398` is already correct.
* The other entries (P-09, P-11, P-12, P-16, P-18, P-19, P-21, P-22, P-24 to P-26) were identified from the scan output and the matching source line only. They were not read in full or timed, so treat them as likely, not confirmed.
* Section 11 verification: see 11.6. Section 12 verification: see 12.7.

## 11. External calls and blocking operations

Nature: **static analysis, no runtime profiling.** No external request (HTTP, SMTP, S3 or socket call) was made while producing this section. Timeouts below are read from source, not measured.

### 11.1 Method

* `ext.py` (not committed) parses every `.py` file in `ce` and `ee` with `ast`, skipping `tests/`, `migrations/`, `upgrades/`, `demo/`, `static/`, `iot_drivers/` and `test_*`. It detects `requests.*` and session calls, `urlopen`, `http.client`, `smtplib`, `imaplib`/`poplib`, `socket`, `subprocess`, `boto3`, `paramiko`, `ftplib`, `ldap`, and `time.sleep`. It records the `timeout=` keyword if present and classifies the enclosing function.
* **Reachability classes** (from decorators, file path and function name only; the scan does not follow callers):
  * **controller**: `@http.route` or a file under `controllers/`. Worst case: the worker is held for the whole call.
  * **compute / onchange / ORM override / button**: blocks the user, and holds the request transaction and any row locks taken so far.
  * **cron**: lower risk, but it can exceed `limit_time_real_cron` and, with a single cron thread, it delays every other cron.
  * **mail**: `ir.mail_server` and mail queue, checked separately.
  * **method**: a helper whose caller was not resolved (about 75% of hits). These are *likely*, not confirmed, until the caller is read.
* Excluded as offline or test-only: `iot_drivers`, `iot_handlers`, `setup/`, `doc/`, tests, migrations. After removing `urllib.parse` string helpers, the scan counted:

| | ce | ee |
|---|---|---|
| call sites (network, subprocess, sleep) | 180 | 216 |
| network call sites | 150 | 213 |
| network sites with no visible `timeout=` | 9 | 17 |
| `time.sleep` | 20 | 3 |
| `subprocess` | 10 | 0 |
| network sites in controllers or controller helpers | 17 | 19 |
| in compute / onchange | 1 | 6 |
| in button actions | 5 | 8 |
| in cron | 1 | 1 |

"No visible `timeout=`" is an upper bound: a timeout passed through `**kwargs` or set with `setdefault` is invisible to the scan. Known false positives are removed from this count: `l10n_pl_edi/tools/ksef_api_service.py:57` and `l10n_es_edi_tbai_document.py:205` (timeout set elsewhere), `auth_timeout` `session.get` (dict lookup), `l10n_be_hr_payroll/models/utils.py` (paramiko timeouts set), `urllib3.filepost.encode_multipart_formdata` (not a network call) and the `service/server.py` listening-socket checks. A retry loop with `sleep` is flagged separately.

### 11.2 Sizing guidance (generic)

* A blocked external call holds one HTTP worker, one DB cursor (the request transaction) and possibly row locks for as long as it waits. With a prefork server, `workers` slow calls stop all non-gevent HTTP traffic. The long-polling/websocket port serves only the bus.
* `limit_time_real` kills the worker process at that wall time, and `limit_time_real_cron` does the same for crons. A call whose timeout (or a retry loop whose sum) exceeds the limit ends in a killed worker, not a clean timeout error. Odoo's default is 120 s for `limit_time_real`.
* Size `workers`, `max_cron_threads` and `db_maxconn` against the **expected number of concurrent slow calls**, not only against the number of users. Code that opens an extra cursor in the same request (a separate session store, a token-refresh cursor) uses two connections per request, so `db_maxconn` must cover about 2 x workers + cron threads + headroom.
* With one cron thread, one slow cron delays all others. Put slow integrations on their own schedule and bound them with a time budget.

### 11.3 Findings (P-27 onward)

Severity: **High** = synchronous external call in an interactive request, compute or controller path with no timeout or a long one. **Medium** = call held inside a DB transaction, call in a compute/button with a bounded timeout, or a cron that can exceed the cron limit. **Low** = bounded, deliberate rate-limit sleeps.
Status: **confirmed** = the surrounding code was read. **likely** = from scan output and the matching lines only.

| ID | Sev | Location | Call | Timeout | Reachability | Why it blocks | Suggested fix | Status |
|---|---|---|---|---|---|---|---|---|
| P-27 | High | `ce/addons/web_unsplash/controllers/main.py:37,88,139` | `requests.get` (api.unsplash.com, images.unsplash.com) | none | controller (`fetch_unsplash_images`, `save_unsplash_url`, a GET per image inside a loop) | Worker held until the TCP stack gives up, then `limit_time_real` kills it. | Override with `timeout=(3.05, 10)`; fetch images in one bounded loop with an overall deadline | confirmed |
| P-28 | High | `ce/addons/website/controllers/main.py:848` (`seo_suggest`) | `requests.get('http://google.com/complete/search')` | none | controller | Each SEO keyword keystroke can hold a worker; plain `http://`, only `OSError` is caught | `timeout=(3.05, 5)`, plus a client-side debounce | confirmed |
| P-29 | High | `ce/addons/html_editor/controllers/main.py:526,532` (`save_library_media`) | `requests.post` then `requests.get` per media | none | controller | N media means N+1 serial downloads, each unbounded, and the files are written in the same request. | `timeout=(3.05, 15)`; cap the number of media per call; move bulk downloads to a cron or queue | confirmed |
| P-30 | High | `ce/addons/base_geolocalize/models/base_geocoder.py:95,157` | `requests.get` (OpenStreetMap, Google Maps) | none | method, called from partner geolocate action and batch geocoding | A rate-limited or hanging geocoder blocks a worker, and batch geocoding repeats it per partner while the transaction is open | `timeout=(3.05, 10)`; batch through a cron | likely |
| P-31 | High | `ee/social_facebook/models/social_stream_post.py:83,153`; `social_youtube/.../social_stream_post.py:62,108`; `social_instagram/.../social_stream_post.py:106`; `social_instagram/controllers/main.py:97` | `requests.get/put/delete` | none (the sibling `requests.post` at `social_stream_post.py:151` has `timeout=5`) | method / button (comment, like, delete) and a controller helper | User clicks wait on Meta/Google; the mix of bounded and unbounded calls in one file shows the omission is accidental | Add `timeout=(3.05, 5)` everywhere | confirmed (facebook), likely (others) |
| P-32 | Med | `ee/social_facebook/models/social_account.py:53,126`; `social_linkedin/models/social_account.py:103`; `social_instagram/models/social_account.py:50,118` | `requests.get`, 3 or more per account | 5 s | compute (`_compute_statistics*`) | A compute that makes several HTTP calls per account runs on every form or kanban read; 5 s each, per account, serial | Store the statistics and refresh from a cron; compute only reads stored values | confirmed (facebook), likely (others) |
| P-33 | High | `ee/delivery_usps/models/usps_request.py:135,267,307`; `ee/delivery_easypost/models/easypost_request.py:31,33`; `ee/delivery_easypost/tools/main.py:41` | `requests.get/post` | none | method, called from shipping-rate lookup and label generation on sale order and picking buttons | A carrier rate request on a sale order blocks the salesperson and the worker; rates are fetched on every "Add shipping" | `timeout=(3.05, 15)`; cache rates per order lines; circuit breaker after N failures | likely (lines read, callers not traced) |
| P-34 | High | `ee/l10n_uk_reports/models/hmrc_vat_obligation.py:78,228`; `hmrc_service.py:80` | `requests.get/post/request` | none | button (`action_submit_vat_return`) | VAT submission blocks the worker; a hang gives the user a 240 s kill and an unknown submission state | `timeout=(3.05, 30)`; record the attempt before the call and reconcile after | confirmed (:228) |
| P-35 | High | `ee/l10n_be_intervat/controllers/main.py:77` | `requests.post` (OAuth token) | none | controller (`callback`) | OAuth callback holds a worker while the token endpoint answers | `timeout=(3.05, 10)` | confirmed |
| P-36 | High | `ee/l10n_de_pos_cert/models/res_company.py:57,98` | `requests.post` (Fiskaly auth) | **300 s** | method on the POS path | The timeout is longer than the default `limit_time_real` (120 s), so the worker is killed before `requests` raises | Cap at `(3.05, 30)`; refresh the token from a cron | likely |
| P-37 | Med | `ce/odoo/addons/base/models/ir_actions_report.py:50,500`; `98,131` | `subprocess.run` wkhtmltopdf/wkhtmltoimage (and `Popen` for version checks) | none | report rendering (button or controller) | A stuck wkhtmltopdf (for example one waiting for a remote asset) holds the worker until `limit_time_real`; PDF rendering is already CPU-heavy | Pass `timeout=` to `subprocess.run` through an override; set `report.url` to a local URL so it needs no outbound fetch | confirmed (:50) |
| P-38 | Med | `ce/addons/auth_ldap/models/res_company_ldap.py:108` | `ldap.initialize` and a bind | none (no `OPT_NETWORK_TIMEOUT`) | login path (`_connect`) | An unreachable LDAP server blocks every login that tries LDAP | `connection.set_option(ldap.OPT_NETWORK_TIMEOUT, 5)` in an override | confirmed |
| P-39 | Med | `ee/hr_expense_extract/models/hr_expense.py:198` | `time.sleep(1)` x up to 10, each followed by `_check_ocr_status()` (HTTP) | inherited | callback on mobile upload | Polls inside the request: up to 10 s of sleep plus 10 HTTP calls, with the transaction open | Return at once and let the existing cron or a client poll complete the check | confirmed |
| P-40 | Med | `ce/addons/l10n_hu_edi/wizard/l10n_hu_edi_cancellation.py:38`; `l10n_hu_edi/models/account_move_send.py:86`; `l10n_pl_edi/models/account_move_send.py:112`; `l10n_pl_edi/tools/ksef_api_service.py:327` | `time.sleep` between status polls | n/a | button / send wizard | Sleeps while the user waits and the worker is held | Poll from a cron, show "pending" | likely |
| P-41 | Med | `ee/sale_shopee/utils.py:137` (and `sale_amazon/utils.py:95,161,163,310,357` with 60 s) | `requests.request` | none (Shopee); 60 s (Amazon) | method, called from sync crons and from buttons | Shopee call is unbounded. Amazon's 60 s is bounded but, in a cron loop over orders, adds up | Add `timeout=(3.05, 30)` in Shopee's helper | likely |
| P-42 | Med | `ce/addons/mail/models/mail_thread.py:3405` (`force_send=True, send_after_commit=True`); `ce/odoo/addons/base/models/ir_mail_server.py:45,500,502` | `smtplib.SMTP` / `SMTP_SSL` | `SMTP_TIMEOUT = 60` | mail: `message_notify` and `_notify_thread` send directly after commit when fewer than 50 recipients (`mail_notify_force_send`) | The 60 s timeout is per socket operation (connect, EHLO, DATA), so a slow server can exceed 60 s in total, inside the posting user's request | Set `mail.mail_notify_force_send` / `mail.force_send` off for high volume so mail goes through the queue cron; use an async relay | likely |
| P-43 | Low | `ee/l10n_ec_edi_stock/models/stock_picking.py:499`; `ee/delivery_starshipit/models/delivery_carrier.py:299` (1 s); `ce/addons/l10n_my_edi/...:1152` (see P-19) | `sleep(1)` per record | n/a | cron | Deliberate rate-limit sleeps; bounded by the batch the cron processes. Fine unless the batch is unbounded | Cap the batch size or use a time budget | confirmed (starshipit), likely (ec) |

Not listed as findings: call sites that set the timeout through `kwargs` (see 11.1), and no-timeout hits that are false positives or outside the web flow (see section 8). The no-timeout sites are the upper bound; the rows above cover the ones judged real.

### 11.4 Patterns to check in any custom module

The same checks apply to any addon you write or install. Grep or scan for:

* `requests.*`, `urlopen`, `smtplib`, `boto3`, `paramiko`, `ldap` calls with no `timeout=`, and timeouts above `limit_time_real`.
* A synchronous call to a device or a payment terminal inside an ORM method that a user triggers. It holds a worker for the whole device round trip; size `workers` for it or move it to a queue.
* Retry loops that add `time.sleep` between attempts: add the sum of the attempts and the sleeps and compare to `limit_time_real` (request) or `limit_time_real_cron` (cron).
* Crons that loop over an external list without a time budget, and that commit only at the end.
* An extra DB cursor or connection opened per request (custom session store, token refresh): it doubles the pool use per worker.
* Object storage (S3, GCS) clients without `connect_timeout`/`read_timeout`/`retries`, and uploads performed inside the request transaction.

### 11.5 Suggested fixes (used above)

* Always set `timeout=(connect, read)`, for example `(3.05, 10)`. A bare `timeout=30` applies to each phase and not to the total.
* Move the call to a cron job or a queue.
* Commit or release locks before a slow call (for example write a "pending" marker, commit, call, then write the result).
* Use a bounded retry with jitter, and honour `Retry-After`.
* Add a circuit breaker so that a dead endpoint costs one timeout per minute, not one per request.
* Use async mail sending (queue cron) for high volume.
* For boto3: `Config(connect_timeout, read_timeout, retries={'max_attempts': n, 'mode': 'standard'})`, with a shorter config on the request path than in crons.
* Upstream code stays unmodified. Fixes go in as overrides in a custom addon (`_inherit` plus a patched method) or as a report to Odoo support.

### 11.6 Verification

* Opened and read the code around P-27, P-28, P-29, P-30, P-31 (facebook), P-32 (facebook), P-34 (:228), P-35, P-37, P-38, P-39, P-43 (starshipit), and the helper functions behind them. That is 12 of the 17 upstream rows (7 of the 9 High rows: P-27, P-28, P-29, P-30, P-31, P-34, P-35). Rows marked *likely* (P-30 callers, P-31 non-facebook, P-33, P-36, P-40, P-41, P-42, P-43 ec) come from scan output and the matching source lines only.
* Re-opened the cited `path:line` entries of the confirmed rows: `website/controllers/main.py:848`, `web_unsplash/controllers/main.py:88,139` and `html_editor/controllers/main.py:526,532` all match.
* Findings that were dropped after reading: `l10n_be_hr_payroll/models/utils.py` (paramiko `timeout=10`, `banner_timeout=5` are set), `auth_timeout/models/ir_http.py` (dict `.get`), `ksef_api_service.py:57` (timeout set with `setdefault`).
* Not verified: caller chains for the *likely* rows and real latencies. No runtime profiling was done.

## 12. Module-by-module scan

### 12.1 Coverage statement

| Tree | Module directories | Scanned | Not scanned |
|---|---|---|---|
| `ce/addons` | 646 | 628 | 18 |
| `ce/odoo/addons` | 24 | 1 | 23 |
| `ce/odoo` | 1 | 1 | 0 |
| `ee` | 793 | 773 | 20 |
| **total** | **1464** | **1403** | **61** |

* Every directory with a `__manifest__.py` directly under `ce/addons`, `ce/odoo/addons` and `ee` is a row in 12.3 (the `ee` tree has no `addons/` subfolder). `ce/odoo` is one row, the framework: ORM, `http`, `tools`, `service`, `modules`, `fields` and the rest of the package without `addons/`. All 1464 rows appear in 12.3, including the not scanned ones.
* **Not scanned:** modules named `test_*` (test fixtures, 60 directories) and `iot_drivers` (code that runs on the IoT box, not in the server). They are listed with the rating "Not scanned".
* **Skipped directories inside every module:** `tests/`, `migrations/`, `upgrades/`, `demo/`, `static/` (Python only; `static/` is read by the JS/XML pass), `iot_drivers/`, `upgrade_code/`, `i18n/`, and any `test_*.py` file.
* 12,479 Python files were parsed. Files that fail to parse are skipped (none were reported). The JS/XML pass reads `static/` of every module except `lib/`, `tests/` and `*.test.js`.
* **Spreadsheet and other mostly-JS modules:** the Python scan sees only the server part. `spreadsheet*` (30 modules) has no Python hit above Low; its client code is covered only by the JS/XML grep.

### 12.2 Rating rule

Each scanned module gets a score from its counted hits, weighted by reachability. Hand review in 12.4 comes first for high scores. A module with a score of 0 is **Clean**.

| Hit | Interactive | Cron | Wizard / helper |
|---|---|---|---|
| ORM call in loop | 3 | 2 | 0.25 |
| `search([])` without `limit` | 2 | 1 | 0.25 |
| `cr.execute` in loop | 3 | 1.5 | 0.5 |
| `.commit()` | 2 | 0.5 | 0.25 |
| `time.sleep` | 3 | 1 | 0.5 |
| network call with no `timeout=` | 4 | 2 | 1 |
| write/create/unlink in loop | 0.5 | 0.5 | 0.1 |
| `sudo()` in loop (interactive only) | 0.2 | 0 | 0 |
| `search` without `limit` in interactive/cron code | 0.1 | 0.1 | 0 |

Other weights: `search_count` compared or `len(search)` 0.5 each; formatted `cr.execute` 0.25; `flush_*`/`invalidate_*` in loop 0.5; stored compute with dotted `@api.depends` 0.2; stored compute with 8 or more terms 1; `_order` on a non-stored compute 2; JS RPC in loop 1; JS `onWillStart` serial 1; JS `setInterval`, `searchRead` without limit and XML `t-foreach` without `t-key` 0.2 each.

**Rating:** High = score 25 or more; Medium = 8 to under 25; Low = above 0 and under 8; Clean = 0 (no counted hit). The score measures candidates, not confirmed defects. Confirmed defects are the P-IDs in the last column.

Distribution: High 10, Medium 50, Low 501, Clean 842, Not scanned 61.

### 12.3 Tables

Columns: **ORM loop** = interactive/wizard/cron/helper counts of ORM calls in loops. **s([])** = `search([])` without limit, interactive/other. **SQL loop**, **commit**, **sleep**, **write loop**, **sudo loop** = all-path counts. **Stored deps** = stored computes with dotted depends / with 8 or more terms. **No-timeout** = network calls with no visible `timeout=`. **JS/XML** = `setInterval` / RPC-in-loop / serial `onWillStart` / `searchRead` without limit / `t-foreach` without key. "·" = 0. All values are generated.

#### 12.3.1 `ce/odoo` (framework, one row): 1 rows

| Module | Rating | Score | ORM loop (I/W/C/H) | s([]) (I/O) | SQL loop | commit | sleep | write loop | sudo loop | Stored deps (dotted/wide) | No-timeout | JS/XML | Findings |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `odoo` | High | 36.0 | ·/·/·/7 | ·/3 | 29 | 11 | 7 | 22 | 6 | ·/· | 4 | ·/·/·/·/· | P-05, P-37, P-42 |

#### 12.3.2 `ce/odoo/addons`: 24 rows

| Module | Rating | Score | ORM loop (I/W/C/H) | s([]) (I/O) | SQL loop | commit | sleep | write loop | sudo loop | Stored deps (dotted/wide) | No-timeout | JS/XML | Findings |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `base` | High | 64.4 | 8/·/·/25 | ·/9 | 23 | 14 | · | 49 | 35 | 6/· | 4 | ·/·/·/·/· | P-05, P-37, P-42, P-66 |
| `test_access_rights` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_action_bindings` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_assetsbundle` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_auth_custom` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_convert` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_converter` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_data_module` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_data_module_install` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_http` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_inherit` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_inherit_depends` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_inherits` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_inherits_depends` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_lint` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_main_flows` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_mimetypes` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_orm` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_read_group` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_rpc` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_search_panel` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_testing_utilities` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_translation_import` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_uninstall` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |

#### 12.3.3 `ce/addons`: 646 rows

| Module | Rating | Score | ORM loop (I/W/C/H) | s([]) (I/O) | SQL loop | commit | sleep | write loop | sudo loop | Stored deps (dotted/wide) | No-timeout | JS/XML | Findings |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `account` | High | 106.5 | 15/5/·/40 | ·/1 | 9 | 2 | · | 47 | 58 | 46/16 | · | ·/·/·/·/· | P-07, P-08, P-09, P-10, P-51, P-52 |
| `account_add_gln` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_check_printing` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 4 | ·/· | · | ·/·/·/·/· |  |
| `account_debit_note` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_edi` | Low | 6.0 | ·/·/·/· | 2/2 | · | 1 | · | 5 | 7 | 2/· | · | ·/·/·/·/· |  |
| `account_edi_proxy_client` | Low | 0.2 | ·/·/·/· | ·/· | · | 1 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_edi_ubl_cii` | Low | 2.6 | ·/·/·/10 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `account_fleet` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 2/· | · | ·/·/·/·/· |  |
| `account_payment` | Medium | 13.8 | 4/2/·/· | ·/1 | · | · | · | 2 | 5 | ·/· | · | ·/·/·/·/· | P-53 |
| `account_payment_interco` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `account_peppol` | Medium | 10.4 | 2/·/·/3 | ·/1 | 1 | 9 | · | 3 | 4 | ·/· | · | ·/·/·/·/· |  |
| `account_peppol_advanced_fields` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_peppol_response` | Low | 0.5 | ·/·/·/· | ·/1 | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `account_qr_code_emv` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_qr_code_sepa` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_tax_python` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_test` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_update_tax_tags` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `analytic` | Low | 7.2 | 2/·/·/3 | ·/· | · | · | · | 1 | 1 | 1/· | · | ·/·/·/·/1 |  |
| `api_doc` | Low | 2.1 | ·/·/·/· | 1/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· | P-63 |
| `attachment_indexation` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `auth_ldap` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | 1 | ·/·/·/·/· | P-38 |
| `auth_oauth` | Low | 2.2 | ·/·/·/· | ·/· | · | 1 | · | · | 1 | ·/· | · | ·/·/·/·/· | P-20 |
| `auth_passkey` | Low | 3.1 | ·/·/·/· | ·/· | 1 | · | · | 1 | · | ·/· | · | ·/·/·/·/· | P-68 |
| `auth_passkey_portal` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `auth_password_policy` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `auth_password_policy_portal` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `auth_password_policy_signup` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `auth_signup` | Low | 2.1 | ·/·/·/· | ·/· | · | 1 | · | 1 | 5 | ·/· | · | ·/·/·/·/· | P-20 |
| `auth_timeout` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `auth_totp` | Low | 3.9 | ·/·/·/· | ·/· | 2 | · | · | · | · | 2/· | · | ·/·/·/·/· | P-68 |
| `auth_totp_mail` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `auth_totp_portal` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `barcodes` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `barcodes_gs1_nomenclature` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `base_address_extended` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `base_automation` | Low | 2.3 | ·/·/·/· | ·/1 | · | · | · | 1 | 10 | ·/· | · | ·/·/·/1/· |  |
| `base_geolocalize` | Low | 2.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | 2 | ·/·/·/·/· | P-30 |
| `base_iban` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `base_import` | Low | 0.5 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `base_import_module` | Low | 5.2 | 1/·/·/4 | ·/1 | · | · | · | 7 | 6 | ·/· | · | ·/·/·/·/· |  |
| `base_install_request` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `base_setup` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `base_sparse_field` | Low | 0.5 | ·/·/·/· | ·/· | 1 | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `base_vat` | Low | 3.1 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `board` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `bus` | Low | 4.0 | ·/·/·/· | ·/· | 1 | 1 | 4 | · | · | ·/· | · | 4/·/·/·/· | P-23 |
| `calendar` | Low | 5.5 | ·/·/·/· | ·/· | · | · | · | 9 | 7 | 1/1 | · | ·/·/·/·/1 |  |
| `calendar_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `certificate` | Low | 0.7 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `cloud_storage` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `cloud_storage_azure` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `cloud_storage_google` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `cloud_storage_migration` | Low | 1.7 | ·/·/·/· | ·/· | 1 | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `contacts` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `crm` | Medium | 18.2 | 3/2/·/4 | 1/2 | 1 | 7 | · | 10 | 1 | 4/· | · | ·/·/·/·/· | P-04 |
| `crm_iap_enrich` | Low | 1.2 | ·/·/·/2 | ·/· | · | 1 | · | 4 | · | ·/· | · | ·/·/·/·/· |  |
| `crm_iap_mine` | Low | 3.4 | 1/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `crm_livechat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `crm_mail_plugin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `crm_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `data_recycle` | Low | 2.0 | ·/·/·/1 | ·/1 | · | 2 | · | 3 | 3 | ·/· | · | ·/·/·/·/· |  |
| `delivery` | Low | 1.7 | ·/1/·/3 | ·/· | · | · | · | 2 | · | 2/· | · | ·/·/·/·/· |  |
| `delivery_mondialrelay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `delivery_stock_picking_batch` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `digest` | Low | 1.6 | ·/·/·/1 | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `event` | Medium | 8.2 | 1/·/·/4 | ·/· | · | 3 | · | 4 | · | 3/· | · | ·/·/·/·/· |  |
| `event_booth` | Low | 0.8 | ·/·/·/· | ·/1 | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `event_booth_sale` | Low | 0.5 | ·/·/·/· | ·/· | · | · | · | 2 | 4 | ·/· | · | ·/·/·/·/· |  |
| `event_crm` | Low | 2.9 | ·/·/1/· | ·/· | · | 1 | · | 4 | · | ·/· | · | ·/·/·/·/· |  |
| `event_crm_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `event_product` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `event_sale` | Low | 1.1 | ·/2/·/· | ·/· | · | · | · | 1 | · | 1/· | · | ·/·/·/·/· |  |
| `event_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `fleet` | Low | 1.2 | ·/·/·/1 | ·/· | · | · | · | 2 | · | 3/· | · | ·/·/·/·/· |  |
| `gamification` | Low | 6.6 | ·/·/·/14 | ·/4 | 1 | 2 | · | 6 | 1 | 1/· | · | ·/·/·/·/· |  |
| `gamification_sale_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `google_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `google_address_autocomplete` | Low | 6.1 | 2/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `google_calendar` | Low | 1.8 | ·/·/·/2 | ·/· | · | 2 | · | 6 | 2 | 1/· | · | ·/·/·/·/· |  |
| `google_gmail` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `google_recaptcha` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr` | Medium | 15.9 | 2/1/·/3 | 1/3 | · | · | · | 7 | 16 | 9/· | · | ·/·/·/1/1 | P-18, P-59 |
| `hr_attendance` | Medium | 9.2 | 2/·/·/3 | ·/· | · | · | · | 1 | 11 | ·/· | · | 1/·/·/·/· |  |
| `hr_calendar` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_expense` | Low | 6.9 | 1/·/·/2 | ·/· | · | · | · | 7 | 6 | 5/1 | · | ·/·/·/·/· |  |
| `hr_fleet` | Low | 6.5 | 2/·/·/1 | ·/· | · | · | · | 2 | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_gamification` | Low | 6.4 | 2/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `hr_holidays` | Low | 6.3 | ·/·/·/3 | ·/2 | · | · | · | 6 | 20 | 3/2 | · | ·/·/·/3/· |  |
| `hr_holidays_attendance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `hr_holidays_homeworking` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_homeworking` | Low | 0.7 | ·/·/·/· | ·/· | · | · | · | · | 3 | ·/· | · | ·/·/·/·/· |  |
| `hr_homeworking_calendar` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_hourly_cost` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_livechat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_maintenance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_org_chart` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_presence` | Low | 0.5 | ·/·/·/2 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment` | Low | 6.1 | 1/1/·/1 | ·/· | · | · | · | 7 | 1 | 5/· | · | ·/·/·/1/· |  |
| `hr_recruitment_skills` | Low | 0.5 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | 1/· | · | ·/·/·/·/· |  |
| `hr_recruitment_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_survey` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_skills` | Low | 2.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | 2/· | · | ·/·/·/·/1 |  |
| `hr_skills_event` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_skills_slides` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `hr_skills_survey` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `hr_timesheet` | Low | 2.4 | ·/·/·/· | ·/2 | · | · | · | 2 | 9 | 5/· | · | ·/·/·/·/· |  |
| `hr_timesheet_attendance` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_work_entry` | Low | 0.8 | ·/1/·/2 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_work_entry_holidays` | Low | 0.3 | ·/·/·/· | ·/1 | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `html_builder` | Low | 0.8 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/2/2 |  |
| `html_editor` | Medium | 12.9 | 1/·/·/1 | ·/· | · | · | · | 2 | · | ·/· | 2 | 2/·/·/2/· | P-29 |
| `http_routing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `iap` | Low | 0.6 | ·/·/·/· | ·/1 | · | 1 | · | 1 | 4 | ·/· | · | ·/·/·/·/· |  |
| `iap_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `iap_mail` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `im_livechat` | Medium | 9.2 | ·/·/·/2 | 1/1 | · | · | · | 8 | 22 | 7/· | · | 1/·/·/·/· |  |
| `iot_base` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `iot_box_image` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `iot_drivers` | Not scanned (runs on the IoT box) | · | · | · | · | · | · | · | · | · | · | · | |
| `l10n_account_edi_ubl_cii_tests` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_account_withholding_tax` | Low | 4.0 | 1/2/·/· | ·/· | · | · | · | 2 | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_account_withholding_tax_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ae` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ae_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ae_ubl_pint` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | · | · | 5/· | · | ·/·/·/·/· |  |
| `l10n_anz_ubl_pint` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ar` | Medium | 11.0 | 3/·/·/· | 1/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ar_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ar_stock` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ar_website_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ar_withholding` | Low | 0.6 | ·/1/·/· | ·/· | · | · | · | 1 | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_at` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_au` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bd` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_restaurant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bf` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bg` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bg_ledger` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bh` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bh_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bj` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bo` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_sales` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_website_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ca` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cd` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cf` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cg` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ch` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 3 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ch_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ci` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cn` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cn_city` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_co` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_co_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cy` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cz` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_de` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_expense` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_purchase` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_repair` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dk` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dk_fik` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_dk_nemhandel` | Low | 5.0 | 1/·/·/1 | ·/1 | · | 4 | · | 1 | 2 | ·/· | · | ·/·/·/·/· |  |
| `l10n_dk_nemhandel_response` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dk_oioubl` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_do` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dz` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ec` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ec_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ec_stock` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ee` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eg` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eg_edi_eta` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_es_edi_facturae` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_edi_sii` | Low | 3.1 | 1/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_edi_tbai` | Low | 3.9 | 1/·/·/· | ·/· | · | 3 | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_edi_tbai_pos` | Low | 0.2 | ·/·/·/· | ·/· | · | 1 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_edi_verifactu` | Low | 1.6 | ·/·/·/· | ·/· | · | 3 | · | · | · | 4/· | · | ·/·/·/·/· |  |
| `l10n_es_edi_verifactu_pos` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_es_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_stock` | Low | 3.0 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_stock_batch` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_et` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eu_oss` | Low | 3.4 | ·/·/·/11 | ·/· | · | · | · | 6 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fi` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fi_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_account` | Low | 0.5 | ·/·/·/· | ·/· | 1 | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_facturx_chorus_pro` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_hr_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_hr_work_entry_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_pdp` | Medium | 11.0 | 1/·/·/1 | ·/· | · | 3 | · | 7 | 3 | 9/4 | · | ·/·/·/·/· |  |
| `l10n_fr_pdp_penalty_rate` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_pdp_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_pos_cert` | Low | 3.9 | 1/·/·/1 | ·/1 | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ga` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gcc_invoice` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gcc_invoice_stock_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gcc_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ge` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gf` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gn` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gq` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gr_edi` | Low | 7.3 | ·/·/3/· | ·/· | · | 2 | · | 1 | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_gr_edi_e_invoo` | Low | 0.8 | ·/·/·/· | ·/· | · | 3 | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gr_edi_e_invoo_bridge` | Low | 0.3 | ·/·/·/· | ·/· | · | 1 | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_gt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gw` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hn` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hr_edi` | Low | 5.0 | 1/·/·/2 | ·/· | · | 2 | · | 7 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hr_kuna` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hu` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hu_edi` | Low | 3.8 | ·/·/·/4 | ·/· | · | 4 | 2 | 7 | 3 | ·/· | · | ·/·/·/·/· | P-40 |
| `l10n_hu_edi_receive` | Low | 0.6 | ·/·/·/2 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_id` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_id_efaktur_coretax` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_id_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ie` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_il` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in` | Low | 4.8 | 1/2/·/· | ·/· | · | · | · | 1 | 1 | 6/· | · | ·/·/·/·/· |  |
| `l10n_in_edi` | Low | 0.6 | ·/·/·/· | ·/· | · | 2 | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_ewaybill` | Low | 0.6 | ·/·/·/· | ·/· | · | 2 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_ewaybill_irn` | Low | 0.2 | ·/·/·/· | ·/· | · | 1 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_ewaybill_stock` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_in_hr_holidays` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 3 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_purchase_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_sale_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_iq` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it_edi` | Medium | 12.6 | 2/·/1/6 | 1/· | · | 1 | · | 2 | 6 | 1/· | · | ·/·/·/·/· |  |
| `l10n_it_edi_doi` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | · | · | 5/· | · | ·/·/·/·/· |  |
| `l10n_it_edi_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it_stock_ddt` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 3 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jo` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jo_edi` | Low | 3.5 | 1/·/·/· | ·/· | · | 1 | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_jo_edi_pos` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_jp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jp_ubl_pint` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke_edi_tremol` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_kh` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_km` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_kr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_kw` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_kz` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_latam_base` | Low | 2.4 | ·/·/·/1 | 1/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· | P-13 |
| `l10n_latam_check` | Low | 4.7 | 1/·/·/· | ·/· | · | · | · | 3 | · | 7/· | · | ·/·/·/·/· |  |
| `l10n_latam_invoice_document` | Low | 3.4 | 1/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lb_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lk_invoice` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lu` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lv` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ma` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mc` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ml` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mn` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mq` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mt_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mu_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_my` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_my_edi` | Low | 6.7 | ·/·/·/· | 1/· | · | 6 | 4 | 2 | · | 2/· | · | ·/·/·/·/· | P-19, P-43 |
| `l10n_my_edi_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_my_ubl_pint` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mz` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ne` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ng` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nl` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_no` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nz` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_om` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pa` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ph` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_bank_verification` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 3 | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_edi` | Low | 2.2 | ·/·/·/· | ·/· | · | 1 | 2 | 5 | 6 | ·/· | · | ·/·/·/·/· | P-40 |
| `l10n_pl_edi_batch` | Low | 1.2 | ·/·/·/· | ·/2 | · | 1 | · | 4 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_edi_jst` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_qa` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_re` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_cpv_code` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_edi` | Low | 4.9 | 1/·/·/· | ·/· | · | 4 | · | 7 | 6 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_edi_stock` | Low | 0.6 | ·/·/·/· | ·/· | · | · | · | · | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_ro_edi_stock_batch` | Low | 0.6 | ·/·/·/· | ·/· | · | · | · | · | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_rs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_rs_edi` | Low | 0.3 | ·/·/·/· | ·/· | · | 1 | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_rw` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa_edi` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa_edi_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa_withholding_tax` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sg` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sg_ubl_pint` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_si` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sn` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_syscohada` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_td` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_test_pos_qr_payment` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tg` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_th` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tn` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_tr_gib_invoice_scenarios` | Low | 0.5 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr_nilvera` | Low | 0.3 | ·/·/·/· | ·/· | · | 1 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr_nilvera_base_vat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr_nilvera_edispatch` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/1/· |  |
| `l10n_tr_nilvera_einvoice` | Low | 0.8 | ·/·/·/1 | ·/· | · | 2 | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr_nilvera_einvoice_extended` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_tw` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tw_edi_ecpay` | Low | 0.7 | ·/·/·/· | ·/· | · | 2 | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_tw_edi_ecpay_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tw_edi_ecpay_website_sale` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tz_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ua` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ug` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uy` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uy_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uz` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ve` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_vn` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_vn_edi_viettel` | Low | 1.9 | ·/·/·/· | ·/· | · | 5 | 1 | 1 | 2 | ·/· | · | ·/·/·/·/· | P-19 |
| `l10n_vn_edi_viettel_pos` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_yt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_za` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_zm_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `link_tracker` | Low | 3.5 | 1/·/·/1 | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `loyalty` | Medium | 8.7 | 2/·/·/1 | ·/· | · | · | · | 7 | 2 | ·/1 | · | ·/·/·/·/· |  |
| `lunch` | Medium | 9.9 | 3/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `mail` | High | 35.4 | 4/5/·/15 | ·/11 | 1 | 6 | · | 35 | 51 | 2/· | · | 3/·/·/2/· | P-12, P-15, P-20, P-42 |
| `mail_bot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `mail_bot_hr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mail_group` | Low | 2.8 | ·/·/·/· | 1/· | · | · | · | 3 | 3 | 1/· | · | ·/·/·/·/· |  |
| `mail_plugin` | Low | 4.3 | ·/·/·/· | 2/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `maintenance` | Low | 6.5 | 2/·/·/· | ·/· | · | · | · | · | · | 2/· | · | ·/·/·/·/· |  |
| `marketing_card` | Low | 7.3 | 2/·/·/· | ·/· | · | 1 | · | 1 | 3 | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing` | Low | 8.0 | 1/·/·/4 | 1/1 | · | 1 | · | 8 | 2 | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_crm_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_event` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_event_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_event_track` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_event_track_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_sale_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_slides` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_sms` | Low | 1.3 | ·/·/·/· | ·/· | 1 | · | · | 2 | 1 | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_themes` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `microsoft_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `microsoft_calendar` | Low | 1.6 | ·/·/·/· | ·/· | · | 3 | · | 5 | 1 | ·/· | · | ·/·/·/·/· |  |
| `microsoft_outlook` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp` | High | 45.2 | 11/·/·/6 | ·/4 | · | · | · | 44 | 8 | 13/1 | · | ·/·/·/·/· | P-49, P-67 |
| `mrp_account` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | 1 | ·/· | · | ·/·/·/·/· |  |
| `mrp_landed_costs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_product_expiry` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_repair` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting` | Low | 5.0 | 1/·/·/1 | ·/2 | · | · | · | 13 | 10 | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting_dropshipping` | Low | 1.0 | ·/·/·/2 | ·/2 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting_landed_costs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting_purchase` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting_repair` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `onboarding` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `partner_autocomplete` | Low | 0.3 | ·/·/·/1 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `partnership` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment` | Low | 3.9 | ·/2/·/· | 1/1 | · | 1 | · | · | 6 | ·/· | · | ·/·/·/·/· |  |
| `payment_adyen` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `payment_aps` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_asiapay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_authorize` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_buckaroo` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_custom` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_demo` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_dpo` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_ecpay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_flutterwave` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_iyzico` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_mercado_pago` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_mollie` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_nuvei` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_paymob` | Low | 0.5 | ·/·/·/2 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_paypal` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_payu` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_razorpay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_redsys` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_stripe` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_toss_payments` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_worldline` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `payment_xendit` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `phone_validation` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `point_of_sale` | High | 47.5 | 10/·/·/17 | 2/· | · | · | · | 22 | 22 | 2/1 | · | 5/·/·/4/1 | P-03, P-11, P-67 |
| `portal` | Low | 2.7 | ·/·/·/· | 1/1 | · | · | · | · | 4 | ·/· | · | ·/·/·/·/· |  |
| `portal_rating` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/1 |  |
| `pos_account_tax_python` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_adyen` | Low | 0.5 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | 1/·/·/·/· |  |
| `pos_cashdro` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_cashmatic` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_discount` | Low | 0.5 | ·/·/·/· | ·/2 | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `pos_dpopay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_edi_ubl` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_event` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_event_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_glory_cash` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `pos_hr` | Low | 0.3 | ·/1/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_hr_restaurant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_imin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_loyalty` | Low | 4.1 | 1/·/·/3 | ·/· | · | · | · | 3 | 4 | ·/· | · | ·/·/·/·/· |  |
| `pos_mercado_pago` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `pos_mollie` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `pos_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_online_payment` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `pos_online_payment_self_order` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `pos_pine_labs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_qfpay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_razorpay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_repair` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `pos_restaurant` | Low | 1.0 | ·/·/·/· | ·/1 | · | · | · | 1 | · | ·/· | · | ·/·/·/·/3 |  |
| `pos_restaurant_adyen` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_restaurant_loyalty` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_restaurant_stripe` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_safaricom` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `pos_sale` | Low | 2.7 | ·/·/·/1 | ·/1 | · | · | · | · | 9 | 2/1 | · | ·/·/·/·/· |  |
| `pos_sale_loyalty` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_sale_margin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order` | Low | 5.2 | 1/·/·/2 | ·/1 | · | · | · | 5 | 4 | ·/· | · | 3/·/·/·/· |  |
| `pos_self_order_adyen` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order_pine_labs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order_qfpay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order_razorpay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order_stripe` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order_viva_com` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_stripe` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_viva_com` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `privacy_lookup` | Low | 0.8 | ·/·/·/1 | ·/1 | · | · | · | 1 | 2 | 1/· | · | ·/·/·/·/· |  |
| `product` | Medium | 19.5 | 3/2/·/6 | 1/2 | · | · | · | 12 | 8 | 9/· | · | ·/·/·/2/· | P-02, P-06, P-16 |
| `product_email_template` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `product_expiry` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 2/· | · | ·/·/·/·/· |  |
| `product_margin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `product_matrix` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project` | Medium | 10.5 | 1/2/·/3 | ·/1 | · | 1 | · | 12 | 16 | 8/· | · | ·/·/·/2/3 | P-57 |
| `project_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_hr_expense` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_hr_skills` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_mail_plugin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_mrp_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `project_mrp_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_mrp_stock_landed_costs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_purchase` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_purchase_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_sale_expense` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_stock_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_stock_landed_costs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_timesheet_holidays` | Low | 0.8 | ·/·/·/1 | ·/· | · | · | · | 5 | 3 | ·/· | · | ·/·/·/·/· |  |
| `project_todo` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase` | Low | 7.2 | 1/·/·/· | ·/· | · | · | · | 5 | 3 | 18/· | · | ·/·/·/·/· | P-58 |
| `purchase_edi_ubl_bis3` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_product_matrix` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_repair` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_requisition` | Low | 1.1 | ·/·/·/1 | ·/· | · | · | · | 3 | 3 | 2/· | · | ·/·/·/·/· |  |
| `purchase_requisition_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_requisition_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_stock` | Low | 4.5 | ·/·/·/4 | ·/2 | · | · | · | 14 | 5 | 3/· | · | ·/·/·/1/· |  |
| `rating` | Low | 1.2 | ·/·/·/· | ·/1 | · | · | · | 2 | 2 | 1/· | · | ·/·/·/·/· |  |
| `repair` | Low | 4.3 | 1/·/·/1 | ·/· | · | · | · | 5 | 7 | 2/· | · | ·/·/·/·/· |  |
| `resource` | Low | 1.1 | ·/·/·/· | ·/1 | · | · | · | · | 1 | 4/· | · | ·/·/·/·/· |  |
| `resource_mail` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `rpc` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale` | Low | 5.7 | 1/·/·/2 | ·/· | · | · | · | 1 | 12 | 7/· | · | ·/·/·/·/· | P-56 |
| `sale_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_edi_ubl` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_expense` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `sale_expense_margin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_gelato` | Low | 1.3 | ·/·/·/4 | ·/· | · | · | · | 3 | · | ·/· | · | ·/·/·/·/· |  |
| `sale_gelato_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_loyalty` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 1 | 3 | ·/· | · | ·/·/·/·/· |  |
| `sale_loyalty_delivery` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_management` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_margin` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 2/· | · | ·/·/·/·/· |  |
| `sale_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_mrp_margin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_pdf_quote_builder` | Low | 5.3 | 1/·/·/· | ·/1 | · | · | · | 3 | 2 | ·/· | · | ·/·/·/·/1 |  |
| `sale_product_matrix` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_project` | Low | 1.7 | ·/·/·/1 | ·/· | · | · | · | 2 | 10 | 4/· | · | ·/·/·/·/· |  |
| `sale_project_stock` | Low | 0.3 | ·/·/·/1 | ·/· | · | · | · | 1 | 2 | ·/· | · | ·/·/·/·/· |  |
| `sale_project_stock_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_purchase` | Low | 0.6 | ·/·/·/1 | ·/· | · | · | · | 3 | 1 | ·/· | · | ·/·/·/·/· |  |
| `sale_purchase_project` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_purchase_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_service` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `sale_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_stock` | Low | 4.6 | 1/·/·/· | ·/· | · | · | · | 3 | 3 | 4/· | · | ·/·/·/2/· |  |
| `sale_stock_margin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_stock_product_expiry` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_timesheet` | Medium | 8.8 | 2/·/·/1 | ·/· | · | · | · | 2 | 8 | 5/· | · | ·/·/·/·/· |  |
| `sale_timesheet_margin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sales_team` | Medium | 9.6 | 1/·/·/· | 3/· | · | · | · | 1 | · | 1/· | · | ·/·/·/·/· |  |
| `sms` | Low | 5.5 | 1/1/·/· | ·/2 | · | · | · | 4 | 1 | ·/· | · | ·/·/·/·/· |  |
| `sms_twilio` | Low | 0.9 | ·/·/·/2 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `snailmail` | Low | 1.2 | ·/·/·/· | ·/· | · | 2 | · | 4 | 1 | ·/· | · | ·/·/·/·/· |  |
| `snailmail_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `social_media` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet` | Low | 1.8 | ·/·/·/1 | ·/1 | · | · | · | · | · | ·/· | · | 4/·/·/2/· |  |
| `spreadsheet_account` | Low | 1.0 | ·/·/·/4 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard` | Low | 0.5 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/1/· |  |
| `spreadsheet_dashboard_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_event_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_hr_expense` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_hr_timesheet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_im_livechat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_pos_hr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_pos_restaurant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_sale_timesheet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_stock_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_website_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_website_sale_slides` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock` | High | 57.9 | 10/4/·/23 | ·/11 | · | 2 | · | 83 | 28 | 25/· | · | ·/·/·/4/· | P-01, P-50 |
| `stock_account` | Low | 6.0 | 1/·/·/3 | ·/1 | · | · | · | 6 | 11 | ·/· | · | ·/·/·/·/1 |  |
| `stock_delivery` | Low | 3.5 | 1/·/·/· | ·/· | · | · | · | 1 | 2 | 1/· | · | ·/·/·/·/· |  |
| `stock_dropshipping` | Low | 1.8 | ·/·/·/2 | ·/3 | · | · | · | 1 | 2 | ·/· | · | ·/·/·/·/· |  |
| `stock_fleet` | Low | 0.5 | ·/·/·/· | ·/· | · | · | · | 3 | · | 1/· | · | ·/·/·/·/· |  |
| `stock_landed_costs` | Low | 1.0 | ·/·/·/1 | ·/· | · | · | · | 3 | · | 2/· | · | ·/·/·/·/· |  |
| `stock_maintenance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_picking_batch` | Low | 4.4 | 1/·/·/2 | ·/· | · | · | · | 4 | 1 | 2/· | · | ·/·/·/·/· |  |
| `stock_sms` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | 3 | ·/· | · | ·/·/·/·/· |  |
| `survey` | Medium | 9.4 | 2/·/·/1 | ·/· | · | · | · | 1 | 2 | 6/· | · | 4/·/·/·/· |  |
| `survey_crm` | Low | 3.0 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `test_base_automation` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_crm_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_discuss_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_event_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_html_field_history` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_import_export` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_mail` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_mail_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_mail_sms` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_mass_mailing` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_resource` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_sale_product_configurators` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_sale_purchase_edi_ubl` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_spreadsheet` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_website` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_website_modules` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_website_slides_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `theme_default` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `transifex` | Low | 1.0 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `uom` | Low | 0.8 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/3/· |  |
| `utm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `web` | Medium | 16.1 | 2/·/·/3 | ·/1 | · | · | · | 12 | 3 | ·/· | · | 1/·/1/9/1 | P-70 |
| `web_hierarchy` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `web_tour` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `web_unsplash` | Medium | 12.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | 3 | ·/·/·/·/· | P-27 |
| `website` | High | 38.7 | 4/·/·/19 | 2/9 | · | · | · | 27 | 22 | ·/· | 1 | 5/1/·/4/· | P-14, P-16, P-17, P-28, P-65, P-70 |
| `website_blog` | Low | 6.2 | 1/·/·/1 | 1/· | · | · | · | 4 | · | ·/· | · | ·/·/·/1/· |  |
| `website_cf_turnstile` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_crm` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_crm_iap_reveal` | Low | 1.2 | ·/·/·/2 | ·/1 | · | 1 | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `website_crm_livechat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_crm_partner_assign` | Medium | 8.9 | ·/·/·/4 | 3/· | 1 | · | · | 8 | 6 | 2/· | · | ·/·/·/·/· |  |
| `website_crm_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_customer` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_event` | Low | 5.2 | 1/·/·/3 | ·/· | · | · | · | 5 | 6 | ·/· | · | 1/·/·/·/· |  |
| `website_event_booth` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_booth_exhibitor` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_booth_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_booth_sale_exhibitor` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_exhibitor` | Low | 0.7 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_event_sale` | Low | 3.2 | 1/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_event_track` | Low | 3.5 | ·/·/·/· | 1/· | · | · | · | 1 | 1 | 4/· | · | 1/·/·/·/· |  |
| `website_event_track_live` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `website_event_track_live_quiz` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_track_quiz` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `website_forum` | Medium | 12.6 | 2/·/·/3 | 1/2 | · | · | · | 4 | 13 | 4/· | · | ·/·/·/1/· | P-67 |
| `website_google_map` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_hr_recruitment` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_hr_recruitment_livechat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_links` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/2/· |  |
| `website_livechat` | Low | 0.5 | ·/·/·/· | ·/· | · | · | · | 1 | 3 | 1/· | · | ·/·/·/·/· |  |
| `website_mail` | Low | 3.2 | 1/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_mail_group` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_mass_mailing` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_mass_mailing_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_partner` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_payment` | Low | 2.0 | ·/·/·/· | 1/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_profile` | Low | 2.4 | ·/·/·/· | 1/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `website_project` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale` | Medium | 9.4 | 1/·/·/4 | ·/4 | · | · | · | 2 | 8 | 4/· | · | ·/·/·/3/· |  |
| `website_sale_autocomplete` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_collect` | Low | 0.3 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_collect_wishlist` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_comparison` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_comparison_wishlist` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_gelato` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_loyalty` | Low | 0.7 | ·/1/·/· | ·/1 | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_mass_mailing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_mondialrelay` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_sale_slides` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_sale_stock` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_sale_stock_wishlist` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_wishlist` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `website_slides` | High | 35.1 | 5/·/·/1 | 1/· | · | · | · | 2 | 14 | 21/9 | · | 1/·/·/·/1 | P-73 |
| `website_slides_forum` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `website_slides_survey` | Low | 0.7 | ·/·/·/· | ·/· | · | · | · | · | 3 | 1/· | · | ·/·/·/·/· |  |
| `website_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_timesheet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |

#### 12.3.4 `ee`: 793 rows

| Module | Rating | Score | ORM loop (I/W/C/H) | s([]) (I/O) | SQL loop | commit | sleep | write loop | sudo loop | Stored deps (dotted/wide) | No-timeout | JS/XML | Findings |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `account_3way_match` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 2/· | · | ·/·/·/·/· |  |
| `account_accountant` | Medium | 10.5 | 1/4/·/1 | ·/1 | 2 | 1 | · | 8 | 2 | 1/· | · | ·/·/·/2/1 | P-21, P-54 |
| `account_accountant_batch_payment` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_accountant_check_printing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_accountant_fleet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_asset` | Low | 5.5 | 1/·/·/2 | ·/· | · | · | · | 12 | 2 | 4/· | · | ·/·/·/·/· |  |
| `account_asset_fleet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_avatax` | Low | 0.7 | ·/2/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `account_avatax_geolocalize` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `account_avatax_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_avatax_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_bank_statement_extract` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_bank_statement_import` | Low | 1.1 | ·/·/·/3 | ·/· | · | 1 | · | 1 | 2 | ·/· | · | ·/·/·/·/· |  |
| `account_bank_statement_import_camt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_bank_statement_import_csv` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `account_bank_statement_import_ofx` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_bank_statement_import_qif` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_base_import` | Low | 1.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/1/1/· |  |
| `account_batch_payment` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | 4/· | · | ·/·/·/·/· |  |
| `account_budget` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_budget_purchase` | Low | 3.1 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_external_tax` | Low | 0.3 | ·/·/·/1 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `account_extract` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_fiscal_categories` | Low | 0.5 | ·/·/·/· | ·/· | 1 | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_fiscal_categories_fleet` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `account_followup` | Low | 1.7 | ·/·/·/2 | ·/1 | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `account_inter_company_rules` | Low | 0.5 | ·/·/·/· | ·/1 | · | · | · | 2 | 1 | ·/· | · | ·/·/·/·/· |  |
| `account_intrastat` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 2/· | · | ·/·/·/·/· |  |
| `account_invoice_extract` | Low | 1.3 | ·/·/·/4 | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `account_invoice_extract_purchase` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_iso20022` | Low | 1.1 | ·/·/·/· | ·/1 | · | · | · | · | 1 | 3/· | · | ·/·/·/·/· |  |
| `account_iso20022_account_accountant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_loans` | Low | 0.8 | ·/·/·/· | ·/· | · | · | · | 4 | · | 2/· | · | ·/·/·/·/· |  |
| `account_online_payment` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_online_synchronization` | Low | 8.0 | 1/2/·/2 | ·/1 | · | 8 | · | 7 | 4 | ·/· | · | ·/·/·/·/· |  |
| `account_reports` | Medium | 22.3 | 2/3/·/14 | 1/7 | 5 | · | · | 14 | 15 | 2/· | · | ·/·/·/·/· | P-21, P-71 |
| `account_reports_cash_basis` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_saft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_saft_import` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `account_sepa_direct_debit` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `account_transfer` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `account_winbooks_import` | Low | 3.2 | ·/·/·/12 | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `accountant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `accountant_fleet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `accountant_hr_expense` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `accountant_knowledge` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `ai` | Low | 3.3 | ·/·/·/2 | ·/1 | · | · | · | 9 | 2 | ·/· | · | ·/·/1/1/· |  |
| `ai_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_app` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `ai_auto_install` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_crm` | Low | 0.6 | ·/·/·/· | ·/2 | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `ai_crm_livechat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_documents` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `ai_documents_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_documents_source` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `ai_fields` | Low | 3.1 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_knowledge` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_livechat` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `ai_server_actions` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_website` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `ai_website_livechat` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `analytic_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `appointment` | Low | 5.3 | 1/·/·/· | ·/· | · | · | · | · | 2 | 4/· | · | ·/·/·/·/1 |  |
| `appointment_account_payment` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `appointment_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `appointment_google_calendar` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `appointment_google_reserve` | Low | 3.9 | 1/·/·/· | ·/1 | · | · | · | · | 4 | ·/· | · | ·/·/·/·/· |  |
| `appointment_hr` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `appointment_hr_recruitment` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `appointment_microsoft_calendar` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `appointment_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `approvals` | Low | 3.5 | 1/·/·/· | ·/· | · | · | · | 3 | · | 1/· | · | ·/·/·/·/· |  |
| `approvals_purchase` | Low | 1.5 | ·/·/·/2 | ·/· | · | · | · | 8 | 2 | 1/· | · | ·/·/·/·/· |  |
| `approvals_purchase_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `base_automation_hr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `contacts_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `crm_enterprise` | Low | 0.7 | ·/·/·/2 | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `crm_enterprise_partner_assign` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `crm_helpdesk` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `crm_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `currency_rate_live` | Low | 0.8 | ·/·/·/2 | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `data_cleaning` | Medium | 11.8 | 1/·/·/3 | ·/3 | 5 | 4 | · | 8 | 2 | ·/· | · | ·/·/·/·/· | P-21, P-72 |
| `data_merge_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `data_merge_helpdesk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `data_merge_project` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `data_merge_stock_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `data_merge_utm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `databases` | Low | 1.4 | ·/·/·/· | ·/· | · | · | · | 8 | 4 | ·/· | · | ·/·/·/·/· |  |
| `databases_auth` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `delivery_bpost` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `delivery_dhl` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 3 | ·/· | · | ·/·/·/·/· |  |
| `delivery_dhl_rest` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `delivery_easypost` | Low | 3.5 | ·/·/·/1 | ·/· | · | · | · | 3 | · | ·/· | 3 | ·/·/·/·/· | P-33 |
| `delivery_envia` | Low | 0.7 | ·/·/·/· | ·/· | · | · | · | 1 | · | 3/· | · | ·/·/·/·/· |  |
| `delivery_fedex` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `delivery_fedex_certified` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `delivery_fedex_rest` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `delivery_iot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `delivery_sendcloud` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `delivery_shiprocket` | Low | 0.9 | ·/·/·/2 | ·/· | · | · | · | 4 | · | ·/· | · | ·/·/·/·/· |  |
| `delivery_starshipit` | Low | 1.4 | ·/·/·/· | ·/· | · | 1 | 1 | 4 | · | ·/· | · | ·/·/·/·/· | P-43 |
| `delivery_ups` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `delivery_ups_rest` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `delivery_usps` | Low | 3.8 | ·/·/·/3 | ·/· | · | · | · | · | · | ·/· | 3 | ·/·/·/·/· | P-33 |
| `delivery_usps_rest` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `digest_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents` | Low | 4.7 | ·/1/·/· | ·/· | 2 | · | · | 12 | 11 | 6/· | · | ·/·/·/·/2 | P-22 |
| `documents_account` | Low | 0.7 | ·/·/·/2 | ·/· | · | · | · | 1 | 2 | ·/· | · | ·/·/·/·/· |  |
| `documents_account_peppol` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_approvals` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_fleet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_fsm` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `documents_hr` | Low | 0.9 | ·/·/·/· | ·/1 | · | · | · | 2 | 3 | ·/· | · | ·/·/·/·/· |  |
| `documents_hr_expense` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `documents_hr_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_hr_payroll` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 1 | 2 | ·/· | · | ·/·/·/·/· |  |
| `documents_l10n_be_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_l10n_ch_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_l10n_hk_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_l10n_ke_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_l10n_mx_hr_payroll_account_edi` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_product` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `documents_project` | Low | 0.3 | ·/·/·/· | ·/1 | · | · | · | · | 4 | ·/· | · | ·/·/·/·/· |  |
| `documents_project_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_project_sign` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `documents_sign` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `documents_spreadsheet` | Low | 0.7 | ·/·/·/· | ·/· | · | · | · | 3 | · | ·/· | · | ·/·/·/1/· |  |
| `documents_spreadsheet_survey` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `equity` | Medium | 16.8 | 5/·/·/· | ·/1 | · | · | · | 5 | · | ·/· | · | ·/·/·/·/1 |  |
| `esg` | Low | 3.8 | ·/·/·/1 | ·/2 | · | · | · | 4 | · | 7/1 | · | ·/·/·/·/· |  |
| `esg_csrd` | Medium | 10.8 | 3/·/·/1 | ·/· | · | · | · | 4 | 4 | 2/· | · | ·/·/·/·/· |  |
| `esg_csrd_ai` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `esg_csrd_hr` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `esg_csrd_hr_fleet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `esg_hr` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `esg_hr_fleet` | Low | 0.3 | ·/1/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `esg_project` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `event_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `event_iot` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `event_sale_iot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `event_social` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `frontdesk` | Low | 3.9 | 1/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | 3/·/·/·/· |  |
| `helpdesk` | Low | 4.8 | ·/1/·/4 | ·/2 | · | · | · | 3 | 2 | 7/· | · | ·/·/·/·/· |  |
| `helpdesk_account` | Low | 0.9 | ·/3/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_fsm` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_fsm_report` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_fsm_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_mail_plugin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_repair` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_sale_loyalty` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_sale_timesheet` | Low | 4.2 | 1/·/·/1 | ·/· | · | · | · | 1 | 2 | 2/· | · | ·/·/·/·/· |  |
| `helpdesk_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_stock` | Medium | 10.0 | 3/3/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· | P-61 |
| `helpdesk_stock_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `helpdesk_timesheet` | Low | 0.9 | ·/·/·/1 | ·/· | · | · | · | 1 | · | 1/· | · | ·/·/·/1/· |  |
| `hr_appraisal` | Low | 4.3 | ·/·/·/· | ·/1 | · | · | · | 7 | 17 | 9/· | · | ·/·/1/·/· |  |
| `hr_appraisal_skills` | Low | 2.4 | ·/·/·/· | ·/· | · | · | · | 4 | 1 | 4/· | · | ·/·/·/·/· |  |
| `hr_appraisal_survey` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | 3 | 2 | 2/· | · | ·/·/·/·/· |  |
| `hr_attendance_gantt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_contract_salary` | Medium | 18.4 | 1/·/·/· | 6/· | · | · | · | · | 6 | 2/· | · | ·/·/·/·/· | P-64 |
| `hr_contract_salary_holidays` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `hr_contract_salary_payroll` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_expense_extract` | Low | 0.9 | ·/·/·/1 | ·/· | · | · | 1 | 1 | · | ·/· | · | ·/·/·/·/· | P-39 |
| `hr_expense_predict_product` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_expense_stripe` | Low | 4.8 | 1/·/·/1 | ·/1 | · | 2 | · | 1 | 14 | ·/· | · | ·/·/·/·/· |  |
| `hr_expense_stripe_demo` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 5 | ·/· | · | ·/·/·/·/· |  |
| `hr_gantt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_holidays_gantt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `hr_mobile` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll` | Medium | 17.0 | 2/1/·/1 | ·/3 | · | · | · | 11 | 5 | 15/2 | · | ·/·/·/1/1 | P-55 |
| `hr_payroll_account` | Low | 1.8 | ·/·/·/1 | ·/2 | 1 | · | · | 5 | · | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll_account_iso20022` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll_attendance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll_expense` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll_fleet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll_holidays` | Low | 0.5 | ·/·/·/2 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll_planning` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_payroll_sale_commission` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_ai` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_extract` | Low | 3.7 | 1/·/·/1 | ·/1 | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_integration_base` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | 2 | 2 | 1/· | · | ·/·/·/·/· |  |
| `hr_recruitment_integration_monster` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_integration_skills_monster` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_integration_website` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_integration_website_monster` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_reports` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_recruitment_sign` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_referral` | Low | 7.5 | 2/·/·/· | ·/3 | · | · | · | 1 | 3 | ·/· | · | ·/·/·/·/· |  |
| `hr_sign` | Low | 6.8 | 2/·/·/· | ·/1 | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_work_entry_attendance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_work_entry_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_work_entry_holidays_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `hr_work_entry_planning` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `hr_work_entry_planning_attendance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `iap_extract` | Low | 0.8 | ·/·/·/· | ·/1 | · | 2 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `industry_fsm` | Low | 0.6 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/1/· |  |
| `industry_fsm_repair` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `industry_fsm_report` | Low | 3.9 | 1/·/·/1 | ·/· | · | · | · | · | 4 | ·/· | · | ·/·/·/·/· |  |
| `industry_fsm_sale` | Low | 2.3 | ·/·/·/· | ·/· | · | · | · | 3 | 12 | ·/· | · | ·/·/·/1/1 |  |
| `industry_fsm_sale_report` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `industry_fsm_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `industry_fsm_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `industry_fsm_stock` | Low | 1.1 | ·/·/·/1 | ·/· | · | · | · | 5 | 4 | ·/· | · | ·/·/·/·/· |  |
| `iot` | Medium | 12.2 | 2/·/·/· | ·/1 | · | · | 5 | 4 | 1 | ·/· | · | 2/·/·/2/· |  |
| `knowledge` | Low | 4.6 | ·/·/·/4 | ·/· | · | · | · | 12 | 2 | 5/· | · | ·/·/·/5/1 |  |
| `l10n_ae_faf` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ae_hr_payroll` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ae_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ae_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ar_edi` | Low | 2.2 | ·/1/·/1 | ·/· | · | 3 | · | 4 | 4 | 1/· | · | ·/·/·/·/· |  |
| `l10n_ar_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ar_reports_simple` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_at_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_at_pos` | Low | 0.8 | ·/·/·/· | ·/· | · | 3 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_at_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_at_saft` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_au_aba` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_au_hr_payroll` | Low | 2.8 | ·/1/·/2 | ·/· | · | · | · | · | · | 5/1 | · | ·/·/·/·/· |  |
| `l10n_au_hr_payroll_account` | Medium | 8.9 | 2/3/·/4 | ·/· | · | · | · | 2 | 4 | 1/· | · | ·/·/·/·/· |  |
| `l10n_au_hr_payroll_api` | Low | 0.7 | ·/·/·/· | ·/· | · | · | · | 5 | 2 | 1/· | · | ·/·/·/·/· |  |
| `l10n_au_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bd_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bd_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bd_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_coda` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_coda_extension_number` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_codabox` | Low | 2.3 | ·/·/·/3 | ·/· | · | 3 | · | 4 | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_codaclean` | Low | 0.8 | ·/·/·/· | ·/· | · | 2 | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_fiscal_categories` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_fiscal_categories_fleet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_contract_salary` | Low | 7.2 | 2/·/·/· | ·/· | · | · | · | · | 2 | 2/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll` | Medium | 17.3 | ·/11/·/7 | ·/1 | · | · | · | 74 | 2 | 3/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_acerta` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_attendance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_dimona` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_dimona_auto` | Medium | 16.8 | 5/·/·/3 | ·/· | · | · | · | 6 | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_fix` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_fleet` | Medium | 10.6 | 3/·/·/· | ·/· | · | · | · | · | 2 | 5/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_group_s` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_partena` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_prisma` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_sd_worx` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_hr_payroll_ucm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_intervat` | Low | 4.3 | ·/·/·/· | ·/· | · | 1 | · | · | · | ·/· | 1 | ·/·/·/·/· | P-35 |
| `l10n_be_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox` | Low | 1.0 | ·/·/·/3 | ·/· | · | 1 | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox_hr` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox_hr_pos_blackbox_be` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox_loyalty` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox_pos_blackbox_be` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox_self_order` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox_settle_due` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_pos_blackbox_urban_piper` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_reports` | Low | 6.7 | 1/·/·/1 | ·/1 | · | · | · | · | · | 16/· | · | ·/·/·/·/· |  |
| `l10n_be_reports_client_nihil` | Low | 0.2 | ·/1/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_reports_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_reports_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_reports_vat_comment` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_saft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_be_soda` | Low | 3.8 | 1/·/·/2 | ·/· | · | · | · | 3 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bf_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bg_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bg_reports_ledger` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bg_saft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bh_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bj_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_bo_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_avatax` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_avatax_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi` | Low | 0.3 | ·/·/·/· | ·/· | · | 1 | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi_fiscal_reform` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi_pos` | Low | 4.0 | 1/·/·/1 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi_pos_fiscal_reform` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi_sale_fiscal_reform` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_edi_website_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_br_website_sale_fiscal_reform` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ca_check_printing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ca_payment_cpa005` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ca_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cd_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cf_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cg_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ch_hr_payroll` | Medium | 14.1 | 1/·/·/13 | ·/· | · | · | · | 39 | 1 | 17/· | · | ·/·/·/·/· |  |
| `l10n_ch_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ch_hr_payroll_elm_transmission_5_3` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ch_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ci_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_edi` | Low | 7.4 | 1/·/·/9 | ·/· | · | 5 | · | 6 | 4 | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_edi_exports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_edi_factoring` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_edi_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_edi_stock` | Low | 1.1 | ·/·/·/1 | ·/· | · | 2 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_edi_stock_reform` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_edi_website_sale` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cl_reports_f29` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cm_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cn_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_co_dian` | Low | 2.6 | ·/·/·/1 | ·/· | · | 4 | · | 4 | 2 | 3/· | · | ·/·/·/·/· |  |
| `l10n_co_edi` | Low | 2.3 | ·/·/·/· | 1/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_co_edi_mandate` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_co_edi_pos` | Low | 4.6 | 1/·/·/· | ·/· | · | 2 | · | 1 | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_co_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cy_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cz_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_cz_reports` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 2/· | · | ·/·/·/·/· |  |
| `l10n_de_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_de_pos_cert` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· | P-36 |
| `l10n_de_pos_res_cert` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_de_reports` | Low | 1.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | 1/· | · | ·/·/·/·/· |  |
| `l10n_de_reports_elster` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_account_followup` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_industry_fsm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_din5008_sale_renting` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dk_intrastat` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dk_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dk_saft_import` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_do_check_printing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_do_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_dz_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ec_edi` | Low | 2.2 | ·/2/·/6 | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ec_edi_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ec_edi_stock` | Low | 2.1 | ·/·/·/· | ·/· | · | 1 | 1 | 5 | 2 | ·/· | · | ·/·/·/·/· | P-43 |
| `l10n_ec_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ec_reports_ats` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ee_intrastat` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ee_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eg_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eg_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eg_iot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eg_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_employment_hero` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_real_estates` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_reports` | Low | 1.9 | ·/·/·/1 | ·/· | 1 | · | · | 5 | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_es_reports_2024` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_reports_2025` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_reports_pos` | Low | 1.8 | ·/·/·/1 | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `l10n_es_sale_amazon` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_et_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eu_iot_scale_cert` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_eu_oss_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fi_edi` | Low | 0.7 | ·/·/·/1 | ·/· | · | · | · | 4 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fi_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fi_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_fec_import` | Low | 0.5 | ·/·/·/1 | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_intrastat` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_fr_reports` | Low | 1.1 | ·/·/·/2 | ·/· | · | 1 | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_ga_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gn_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gq_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gr_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gt_edi` | Low | 1.1 | ·/·/·/· | ·/· | · | 1 | · | · | 4 | ·/· | · | ·/·/·/·/· |  |
| `l10n_gt_edi_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_gw_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hk_hr_payroll` | Low | 7.8 | 2/·/·/3 | ·/· | · | · | · | 2 | 2 | 4/· | · | ·/·/·/·/· |  |
| `l10n_hk_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hk_hr_payroll_empf` | Low | 1.4 | ·/·/·/1 | ·/1 | · | · | · | 1 | · | 2/· | · | ·/·/·/·/· |  |
| `l10n_hk_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hr_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hr_kuna_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hr_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_hu_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_id_hr_payroll` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_id_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_id_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ie_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ie_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_il_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_asset` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_edi_gstr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_hr_payroll` | Medium | 8.2 | ·/5/·/1 | ·/· | · | · | · | 16 | · | 2/2 | · | ·/·/·/·/· |  |
| `l10n_in_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_pos_urban_piper` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_in_reports` | Low | 5.8 | ·/·/·/10 | ·/· | · | 2 | · | 11 | · | ·/· | · | ·/·/·/1/· |  |
| `l10n_in_reports_gstr_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it_hr_payroll_sd_worx` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it_reports` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_it_riba` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jo_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jo_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jo_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jp_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_jp_zengin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke_edi_oscu` | Low | 3.4 | ·/·/·/4 | ·/1 | · | 1 | · | 8 | 3 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke_edi_oscu_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke_edi_oscu_pos` | Low | 0.2 | ·/·/·/· | ·/· | · | 1 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke_edi_oscu_stock` | Medium | 11.5 | 2/·/1/8 | ·/· | · | 3 | · | 3 | 3 | 1/· | · | ·/·/·/·/· |  |
| `l10n_ke_hr_payroll` | Low | 7.0 | ·/2/·/1 | ·/· | · | · | · | 13 | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ke_reports` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_kh_reports` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_km_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_kr_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_kz_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_latam_invoice_document_inter_company_rules` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lk_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lt_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lt_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lt_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lt_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lt_saft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lt_saft_import` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lu_hr_payroll` | Low | 3.4 | ·/1/·/1 | ·/· | · | · | · | · | · | 14/· | · | ·/·/·/·/· |  |
| `l10n_lu_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lu_reports` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lv_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_lv_tax_report` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ma_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ma_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ma_reports` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_ml_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mn_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mr_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mt_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mu_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_edi` | Medium | 11.8 | 2/·/·/· | ·/· | · | 15 | · | 2 | 2 | 7/· | · | ·/·/·/·/· |  |
| `l10n_mx_edi_extended` | Low | 1.2 | ·/·/·/· | ·/· | · | · | · | · | 5 | 1/· | · | ·/·/·/·/· |  |
| `l10n_mx_edi_landing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_edi_pos` | Low | 1.1 | ·/·/·/2 | ·/· | · | · | · | · | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_mx_edi_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_edi_stock` | Low | 3.6 | 1/·/·/· | ·/· | · | · | · | · | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_mx_edi_website_sale` | Low | 2.2 | ·/·/·/· | 1/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_hr_payroll_account_edi` | Low | 3.6 | 1/·/·/· | ·/· | · | · | · | · | · | 3/· | · | ·/·/·/·/· |  |
| `l10n_mx_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_reports_closing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mx_xml_polizas` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_my_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_my_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_my_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_mz_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ne_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ng_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nl_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nl_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nl_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nl_reports` | Low | 0.5 | ·/·/·/1 | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_nl_returns` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_no_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_no_saft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nz_eft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_nz_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_om_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_edi` | Low | 3.4 | 1/·/·/1 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_edi_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_edi_stock` | Low | 0.6 | ·/·/·/1 | ·/· | · | · | · | 3 | 1 | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_reports` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_reports_lib` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_reports_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pe_reports_stock_landed_costs` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ph_check_printing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ph_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pk_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pk_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pk_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_reports_account_saft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_reports_jpk_fa` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_reports_pos_jpk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pl_reports_vat_eu` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pt_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_pt_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_reports_d300` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_saft` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_saft_import` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ro_saft_stock` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_rs_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_rw_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa_hr_payroll` | Low | 1.0 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sa_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se_bban` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se_pos` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se_returns` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se_sie4_export` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se_sie4_import` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_se_sie_import` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sg_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_si_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_si_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_si_reports_ddv` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sk_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sk_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sk_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_sn_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_syscohada_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_td_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_test_website_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tg_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_th_reports` | Low | 1.1 | ·/·/·/· | ·/· | · | · | · | 11 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tn_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tr_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tw_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_tz_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_ug_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uk_bacs` | Low | 3.1 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uk_hmrc` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uk_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uk_reports` | Low | 7.0 | ·/·/·/1 | ·/· | · | 2 | · | 2 | 2 | ·/· | 3 | ·/·/·/·/· | P-34 |
| `l10n_uk_reports_cis` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `l10n_us_1099` | Low | 0.6 | ·/1/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us_check_printing` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us_direct_deposit` | Low | 0.8 | ·/·/·/· | ·/· | · | 3 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us_hr_payroll` | Medium | 9.5 | 3/·/·/· | ·/· | · | · | · | · | 2 | 1/· | · | ·/·/·/·/· |  |
| `l10n_us_hr_payroll_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us_hr_payroll_adp` | Low | 3.4 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us_payment_nacha` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_us_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uy_edi` | Low | 4.7 | ·/·/1/2 | ·/1 | · | 1 | · | 3 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uy_edi_stock` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uy_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_uz_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_vn_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_za_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `l10n_zm_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mail_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mail_mobile` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `maintenance_worksheet` | Low | 3.5 | 1/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `marketing_automation` | Low | 4.5 | ·/·/·/9 | ·/· | · | 3 | · | 13 | 3 | 1/· | · | ·/·/·/·/· |  |
| `marketing_automation_crm` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `marketing_automation_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `marketing_automation_website_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `marketing_automation_whatsapp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 3 | ·/· | · | ·/·/·/·/· |  |
| `mass_mailing_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_account_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_accountant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_maintenance` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_mps` | Low | 1.9 | ·/·/·/3 | ·/1 | · | · | · | 2 | · | 3/· | · | ·/·/·/·/· |  |
| `mrp_plm` | Medium | 19.9 | 4/·/·/9 | ·/· | · | · | · | 18 | 2 | 8/2 | · | ·/·/·/·/· |  |
| `mrp_subcontracting_account_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_subcontracting_quality` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_workorder` | Low | 3.5 | ·/·/·/1 | ·/· | · | · | · | 5 | · | 1/· | · | ·/·/1/4/· |  |
| `mrp_workorder_expiry` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_workorder_hr_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_workorder_iot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `mrp_workorder_plm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `partner_commission` | Low | 4.6 | 1/·/·/1 | ·/1 | · | · | · | 1 | 3 | 1/· | · | ·/·/·/·/· |  |
| `payment_sepa_direct_debit` | Low | 2.5 | ·/·/1/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `planning` | Medium | 13.2 | 2/2/1/4 | ·/1 | · | · | · | 8 | 4 | 3/· | · | ·/·/·/1/· | P-60 |
| `planning_attendance` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `planning_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `planning_hr_skills` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_account_reports` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_appointment` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/1 |  |
| `pos_avatax` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_barcodelookup` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_blackbox_be` | Medium | 10.0 | 1/·/·/5 | ·/1 | · | · | 2 | 13 | 14 | 1/· | · | ·/1/·/·/· |  |
| `pos_enterprise` | Medium | 9.4 | 2/·/·/1 | 1/2 | · | · | · | 3 | · | ·/· | · | 1/·/·/·/· |  |
| `pos_enterprise_sms_whatsapp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_event_iot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_hr_mobile` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_iot` | Low | 6.6 | 2/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/1/· |  |
| `pos_iot_adam_scale` | Low | 1.0 | ·/·/·/· | ·/· | · | · | 2 | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_iot_ingenico` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_iot_six` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_iot_worldline` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_mobile` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_online_payment_self_order_preparation_display` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `pos_order_tracking_display` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `pos_platform_order` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `pos_platform_order_gofood` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_platform_order_grabfood` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `pos_pricer` | Low | 0.9 | ·/·/·/· | ·/1 | · | · | · | 2 | · | ·/· | · | ·/·/·/2/· |  |
| `pos_restaurant_appointment` | Low | 0.8 | ·/·/·/· | ·/· | · | · | · | 5 | 5 | ·/· | · | ·/·/·/1/· |  |
| `pos_restaurant_preparation_display` | Low | 0.8 | ·/·/·/3 | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `pos_restaurant_urban_piper` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_sale_purchase_stock_inter_company_rules` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_sale_stock_renting` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `pos_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `pos_self_order_iot` | Low | 0.4 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `pos_self_order_preparation_display` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_settle_due` | Low | 0.5 | ·/·/·/· | ·/1 | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `pos_tyro` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_urban_piper` | Medium | 22.3 | 5/·/·/4 | ·/1 | 1 | · | · | 6 | 23 | ·/· | · | 1/·/·/·/· |  |
| `pos_urban_piper_enhancements` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `pos_urban_piper_ubereats` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `product_barcodelookup` | Low | 1.2 | ·/·/·/3 | ·/· | · | 1 | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `product_unspsc` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_account_asset` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_account_budget` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_enterprise` | Low | 0.9 | ·/·/·/· | ·/· | · | · | · | 3 | 1 | ·/· | · | ·/·/·/·/2 |  |
| `project_enterprise_hr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_enterprise_hr_skills` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_forecast` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `project_helpdesk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 4 | ·/· | · | ·/·/·/·/· |  |
| `project_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_hr_payroll_account` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_mrp_workorder_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `project_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `project_timesheet_forecast` | Low | 3.1 | 1/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `project_timesheet_forecast_sale` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_accountant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `purchase_mrp_workorder_quality` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality_control` | Low | 7.5 | 2/·/·/5 | ·/· | · | · | · | 1 | 6 | 1/· | · | ·/·/·/·/· |  |
| `quality_control_iot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality_control_picking_batch` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality_control_worksheet` | Low | 3.5 | 1/·/·/1 | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `quality_iot` | Low | 0.5 | ·/·/·/· | ·/· | · | · | 1 | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `quality_mrp_workorder` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality_mrp_workorder_iot` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality_mrp_workorder_worksheet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `quality_repair` | Low | 0.5 | ·/·/·/1 | ·/· | · | · | · | 2 | 2 | ·/· | · | ·/·/·/·/· |  |
| `room` | Low | 0.7 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `sale_account_accountant` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `sale_amazon` | Low | 2.7 | ·/·/·/4 | ·/3 | · | 1 | · | 5 | · | 1/· | · | ·/·/·/·/· | P-41 |
| `sale_amazon_avatax` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_commission` | Low | 1.1 | ·/·/·/· | ·/1 | · | · | · | 2 | 3 | 1/· | · | ·/·/·/·/· |  |
| `sale_commission_margin` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_commission_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_external_tax` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_lazada` | Low | 1.6 | ·/·/·/2 | ·/· | · | 2 | · | 4 | · | 1/· | · | ·/·/·/·/· |  |
| `sale_management_renting` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_mrp_renting` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_planning` | Low | 0.5 | ·/·/·/· | ·/· | · | · | · | 1 | · | 1/· | · | ·/·/·/·/· |  |
| `sale_project_forecast` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_purchase_inter_company_rules` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | 4 | ·/· | · | ·/·/·/·/· |  |
| `sale_purchase_stock_inter_company_rules` | Low | 0.2 | ·/·/·/1 | ·/· | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `sale_renting` | Low | 1.2 | ·/·/·/· | ·/· | · | · | · | · | · | 5/· | · | ·/·/·/·/· |  |
| `sale_renting_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_renting_intrastat` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_renting_planning` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 3 | 1 | ·/· | · | ·/·/·/·/· |  |
| `sale_renting_project` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_shopee` | Low | 6.5 | 1/·/·/3 | ·/2 | · | 3 | · | 5 | · | ·/· | 1 | ·/·/·/·/· | P-41 |
| `sale_stock_renting` | Low | 7.1 | 2/·/·/1 | ·/1 | · | · | · | 5 | · | ·/· | · | ·/·/·/·/· |  |
| `sale_subscription` | Low | 7.2 | ·/·/·/1 | 1/1 | 1 | 2 | · | 9 | 7 | 5/· | · | ·/·/·/·/· |  |
| `sale_subscription_external_tax` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sale_subscription_partnership` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `sale_subscription_stock` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 4 | ·/· | · | ·/·/·/·/· |  |
| `sale_subscription_timesheet` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `sale_tiktok` | Low | 1.2 | ·/·/·/· | ·/2 | · | 2 | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `sale_timesheet_enterprise` | Low | 0.8 | ·/1/·/· | ·/1 | · | · | · | · | 2 | ·/· | · | ·/·/·/·/· |  |
| `sale_timesheet_enterprise_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sign` | Low | 7.0 | ·/·/·/1 | ·/2 | · | · | · | 16 | 16 | 8/· | · | ·/1/·/1/2 | P-26 |
| `sign_ai` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sign_emsigner` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `sign_itsme` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `snailmail_account_followup` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `social` | Medium | 12.9 | 2/·/·/· | 2/1 | · | 1 | · | 5 | 2 | 1/· | · | ·/·/·/3/1 |  |
| `social_crm` | Low | 0.2 | ·/1/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `social_demo` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `social_facebook` | Low | 4.7 | ·/·/·/1 | ·/· | · | · | · | 6 | 8 | ·/· | 2 | ·/·/·/·/· | P-31, P-32 |
| `social_instagram` | Low | 7.2 | ·/·/·/1 | ·/· | · | · | · | 5 | 8 | ·/· | 2 | ·/·/·/·/· | P-31, P-32 |
| `social_linkedin` | Low | 1.7 | ·/·/·/2 | ·/· | · | · | · | 6 | 5 | ·/· | · | ·/·/·/·/· | P-32 |
| `social_push_notifications` | Low | 4.2 | 1/·/·/2 | ·/1 | · | · | · | 3 | · | ·/· | · | ·/·/·/·/· |  |
| `social_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `social_test_full` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `social_twitter` | Low | 2.2 | ·/·/·/1 | ·/· | · | · | · | 7 | 8 | ·/· | · | ·/·/·/·/· |  |
| `social_youtube` | Low | 3.6 | ·/·/·/· | ·/· | · | · | · | 5 | 10 | ·/· | 2 | 1/·/·/·/· | P-31 |
| `spreadsheet_dashboard_account_accountant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_documents` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_edition` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_helpdesk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_hr_payroll` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_hr_referral` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_marketing_automation` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_mrp_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_purchase_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_sale_renting` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_dashboard_stock` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `spreadsheet_edition` | Low | 1.0 | ·/·/·/2 | ·/· | · | · | · | 2 | 3 | ·/· | · | ·/·/·/1/· |  |
| `spreadsheet_sale_management` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `stock_accountant` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode` | Medium | 10.0 | 2/·/·/· | ·/4 | · | · | · | 8 | · | ·/· | · | 2/·/·/3/· |  |
| `stock_barcode_barcodelookup` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode_mrp` | Low | 5.1 | 1/·/·/· | ·/2 | · | · | · | 4 | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode_mrp_subcontracting` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode_picking_batch` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode_product_expiry` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode_quality_control` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode_quality_control_picking_batch` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_barcode_quality_mrp` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_enterprise` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_fleet_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `stock_intrastat` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `test_ai_fields` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_appointment_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_data_cleaning` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_discuss_full_enterprise` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_documents_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_event_full_enterprise` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_l10n_be_hr_payroll_account` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_l10n_hk_hr_payroll_account` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_l10n_us_hr_payroll_account` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_mail_enterprise` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_marketing_automation` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_sale_subscription` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_sign` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_spreadsheet_edition` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_timer` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_web_cohort` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_web_gantt` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_web_studio` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_website_sale_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `test_whatsapp` | Not scanned (test module) | · | · | · | · | · | · | · | · | · | · | · | |
| `timer` | Low | 1.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `timesheet_grid` | Medium | 13.0 | 1/·/4/· | ·/· | · | · | · | 2 | 7 | ·/· | · | 1/·/·/1/· |  |
| `timesheet_grid_holidays` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip` | Low | 0.9 | ·/·/·/1 | ·/· | · | · | · | · | · | 1/· | · | 2/·/·/·/· |  |
| `voip_ai` | Low | 0.6 | ·/·/·/· | ·/· | · | 1 | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip_helpdesk` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip_hr` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip_hr_recruitment` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip_onsip` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `voip_sms` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `web_cohort` | Low | 3.5 | ·/·/·/2 | ·/· | · | · | · | 6 | · | ·/· | · | ·/·/·/·/· |  |
| `web_enterprise` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `web_gantt` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `web_grid` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `web_map` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `web_mobile` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | 1/·/·/·/· |  |
| `web_studio` | High | 27.0 | 5/10/·/5 | ·/3 | · | · | · | 9 | 11 | ·/· | · | ·/·/·/3/7 | P-24, P-62, P-69 |
| `web_studio_ai_fields` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_appointment` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_appointment_account_payment` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_appointment_crm` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_appointment_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_appointment_sale_project` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_crm_iap_reveal_enterprise` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_delivery_sendcloud` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_documents` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | 1/· | · | ·/·/·/·/· |  |
| `website_enterprise` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/1/· |  |
| `website_event_social` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_track_gantt` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_event_track_social` | Low | 0.2 | ·/·/·/· | ·/1 | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_generator` | Low | 0.6 | ·/·/·/· | ·/· | · | · | · | 2 | 1 | ·/· | · | 2/·/·/·/· |  |
| `website_generator_sale` | Low | 0.2 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/·/· |  |
| `website_helpdesk` | Low | 0.6 | ·/·/·/· | ·/· | · | · | · | 2 | 2 | ·/· | · | ·/·/·/·/· |  |
| `website_helpdesk_forum` | Low | 4.0 | 1/·/·/· | ·/· | · | · | · | 1 | 4 | ·/· | · | ·/·/·/·/· |  |
| `website_helpdesk_knowledge` | Low | 3.0 | 1/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_helpdesk_livechat` | Low | 0.8 | ·/·/·/1 | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_helpdesk_sale_loyalty` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_helpdesk_slides` | Low | 1.4 | ·/·/·/· | ·/2 | · | · | · | · | 4 | ·/· | · | ·/·/·/·/· |  |
| `website_helpdesk_slides_forum` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_knowledge` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_product_barcodelookup` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_dashboard` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_external_tax` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_fedex` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_renting` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_renting_planning` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 1 | ·/· | · | ·/·/·/·/· |  |
| `website_sale_stock_renting` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_sale_subscription` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | 3 | ·/· | · | ·/·/·/·/· |  |
| `website_sale_ups` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `website_studio` | Low | 1.1 | ·/·/·/· | ·/· | · | · | · | 2 | · | ·/· | · | ·/·/·/2/1 |  |
| `whatsapp` | Medium | 20.1 | 5/·/·/5 | ·/1 | · | 1 | · | 8 | 12 | ·/· | · | ·/·/·/·/· | P-67 |
| `whatsapp_account` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_account_followup` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_calendar` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_delivery` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_event` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_hr_referral` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_identifiers` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_oauth` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_payment` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_pos` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_sale` | Clean | 0.0 | ·/·/·/· | ·/· | · | · | · | · | · | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_sign` | Low | 0.3 | ·/·/·/· | ·/· | · | · | · | 1 | 3 | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_stock` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 2 | ·/· | · | ·/·/·/·/· |  |
| `whatsapp_website_sale` | Low | 0.1 | ·/·/·/· | ·/· | · | · | · | 1 | 1 | ·/· | · | ·/·/·/·/· |  |
| `worksheet` | Low | 3.8 | 1/·/·/1 | ·/· | · | · | · | 4 | · | ·/· | · | ·/·/·/·/· |  |

### 12.4 Per-module findings

New IDs continue from P-49 so earlier IDs stay stable. Status: **confirmed** = I opened the cited line and the whole function and the pattern is there. Severity follows the rule in section 3 and depends on whether the field is shown in a list/kanban view, how many rows the table has, and whether the path is interactive. Line numbers are those of the checked-out tree and will drift on upgrade.

| ID | Sev | Module | Location | Pattern | Why it matters | Suggested fix | Status |
|---|---|---|---|---|---|---|---|
| P-49 | High | `mrp` | `ce/addons/mrp/models/product.py:37`<br>`ce/addons/mrp/models/product.py:69`<br>`ce/addons/mrp/models/product.py:146`<br>`ce/addons/mrp/models/product.py:194` | `search_count` per record in `_compute_bom_count` / `_compute_used_in_bom_count` (templates and variants) | One count per product on the product list/kanban, exports and any multi-record read. Domains join `byproduct_ids.product_id`, so each query is a multi-table scan on `mrp.bom`. The fields are displayed in `mrp/views/product_views.xml`. | One `_read_group` on `mrp.bom` by `product_tmpl_id` / `product_id` over `self.ids` (plus one for the byproduct join), then map the counts. | confirmed |
| P-50 | High | `stock` | `ce/addons/stock/models/stock_orderpoint.py:113`<br>`ce/addons/stock/models/stock_orderpoint.py:267`<br>`ce/addons/stock/models/stock_orderpoint.py:279` | `search` of all other warehouses inside `for orderpoint in self` (`_compute_allowed_location_ids`), plus a warehouse search per orderpoint in `_compute_warehouse_id` | The replenishment list shows thousands of orderpoints. The :113 query does not depend on the loop record except through its own warehouse id, so it is repeated with near-identical results for each row, and a domain is rebuilt per row. | Read the warehouses once before the loop (`warehouses = search([])`, then subtract `orderpoint.warehouse_id` in Python); cache the default warehouse per company. | confirmed |
| P-51 | Medium | `account` | `ce/addons/account/models/account_account.py:572` | `search_count` per account in `_compute_related_taxes_amount`, with a multi-hop domain `repartition_line_ids.account_id` | Runs once per account on any read of the field. It is only in the form (smart button), so list views are not hit, but exports and "read many" calls are. | `_read_group` on `account.tax.repartition.line` by `account_id`, restricted to the company taxes, then map to `self`. | confirmed |
| P-52 | Medium | `account` | `ce/addons/account/models/account_payment.py:443`<br>`ce/addons/account/models/account_payment.py:638`<br>`ce/addons/account/models/account_payment.py:647` | journal / destination-account `search(limit=1)` per payment inside `_compute_journal_id` and `_compute_destination_account_id` | Every payment without a usable journal or partner account property triggers a query. Batch creation of payments (register payment on many invoices, bank import, API) repeats the same per-company query. | Group `self` by company and search once per company (`grouped("company_id")`), then assign. | confirmed |
| P-53 | Medium | `account_payment` | `ce/addons/account_payment/models/account_payment.py:66` | `self.search([("source_payment_id","=",payment.id)])` per payment in `_compute_amount_available_for_refund` | One query per payment on the payment list and on the refund wizard. The field is shown in `account_payment_views.xml`. | One `_read_group` on `source_payment_id` summing `amount`, then map. | confirmed |
| P-54 | Medium | `account_accountant` | `ee/account_accountant/models/account_move.py:525` | `account.move.line` `search(bank_domain)` inside `for move in self` (`_compute_payments_widget_to_reconcile_info`) | Per-invoice query on the invoice list or portal when the bank reconciliation widget is shown. Same shape as P-07 in `account`. | Collect the partner/account domain for all moves, search once, and split by partner in Python. | confirmed |
| P-55 | Medium | `hr_payroll` | `ee/hr_payroll/models/hr_payslip.py:343` | `search` per draft payslip in `_compute_negative_net_to_report_display` | One query per draft payslip in the payslip list. The domain depends only on the employee, so a payslip run of N employees issues N queries. | One `_read_group` on `hr.payslip` by `employee_id` for `has_negative_net_to_report`, then map. | confirmed |
| P-56 | Medium | `sale` | `ce/addons/sale/models/sale_order.py:472` | `product.pricelist.search(limit=1)` per order in `_compute_has_active_pricelist` | The domain depends only on the company, but it runs once per order. Orders in a list or an import repeat the same query. | Search once per distinct company (`grouped("company_id")`). | confirmed |
| P-57 | Medium | `project` | `ce/addons/project/models/project_task.py:601` | `ir.attachment.search(...)` per task in `_compute_attachment_ids` | One query per task, on a table that is among the largest in a database. The result is then combined with `message_ids.attachment_ids`, which is a second prefetch per task. | Search once with `res_id in self.ids` and group by `res_id`. | confirmed |
| P-58 | Medium | `purchase` | `ce/addons/purchase/models/analytic_account.py:15` | `search_count` per analytic account with the domain `order_line.invoice_lines.analytic_line_ids.<plan column>` | Each query joins `purchase.order`, its lines, invoice lines and analytic lines. It runs once per analytic account that is read, in the form smart button and in exports. | One `_read_group` per plan over `account.analytic.line` joined to purchase invoice lines, or a stored counter. | confirmed |
| P-59 | Medium | `hr` | `ce/addons/hr/models/hr_version.py:235` | `res.country.state.search([])` (every state of every country) in `_compute_allowed_country_state_ids`, assigned to each version without a country | Loads the whole state table (several thousand rows with all localizations) and writes it into a many2many cache for every record in the batch. | Leave the field empty and use a domain on the field (`country_id`) in the view instead of a computed id list. | confirmed |
| P-60 | Medium | `planning` | `ee/planning/models/planning_slot.py:449` | `planning.slot.template.search(limit=10)` per slot in `_compute_template_autocomplete_ids` | One query per slot in the Gantt and list views, where slots are numerous. | Compute only in the form (`depends` on the editor or onchange), or group slots by (role, company) and search once per group. | confirmed |
| P-61 | Medium | `helpdesk_stock` | `ee/helpdesk_stock/models/helpdesk_ticket.py:51` | Three `_read_group` queries per commercial partner inside `groupby(self, ...)` (`_compute_suitable_product_ids`) | Tickets are grouped by partner, then each group issues sale-line, picking and move-line aggregations. A ticket list with many partners issues three heavy queries per partner. | Aggregate once over all `suitable_partner_ids` of the batch with `partner_id` in the group-by. | confirmed |
| P-62 | Medium | `web_studio` | `ee/web_studio/models/studio_export_model.py:405` | `sudo().search_count(<domain from record>)` on an arbitrary model per record in `_compute_records_count` | Counts the whole table of any model selected in the Studio export (for example `account.move.line`) to show a label, once per row, as superuser. | Use `search_count(domain, limit=<cap>)` and show "N+" over the cap. | confirmed |
| P-63 | Medium | `api_doc` | `ce/addons/api_doc/controllers/api_doc.py:159` | `ir.model.sudo().search([])` then `has_access("read")` and a Model instantiation per model, in a controller | The documentation index touches every model of the registry (thousands with all apps) on each request. | Cache the model list with `ormcache`, or paginate and filter in SQL. | confirmed |
| P-64 | Medium | `hr_contract_salary` | `ee/hr_contract_salary/controllers/main.py:302`<br>`ee/hr_contract_salary/controllers/main.py:305` | `res.country.search([])` and `res.country.state.search([])` without limit in the salary configurator controller helpers | Renders the whole state table (several thousand rows) on a page that candidates can open without a user account. | Search states by the selected country only. | confirmed |
| P-65 | Low | `website` | `ce/addons/website/models/ir_ui_view.py:51`<br>`ce/addons/website/models/res_company.py:14` | `search(limit=1)` per record in `_compute_first_page_id` and `_compute_website_id` | A query per view or company on read. Views are numerous in the technical views list; companies are few. | Group by `view_id` with one `_read_group` / one search `in self.ids`. | confirmed |
| P-66 | Low | `base` | `ce/odoo/addons/base/models/ir_model.py:254`<br>`ce/odoo/addons/base/models/ir_model.py:268`<br>`ce/odoo/addons/base/models/ir_actions.py:740` | `search` / `search_count` per record in the technical computes `_inherited_models`, `_view_ids`, `_compute_show_code_history` | Per model or per server action. These screens are developer-mode only and the tables are small. | Low priority; batch with `_read_group` if the list views are used on large registries. | confirmed |
| P-67 | Low | `point_of_sale`, `whatsapp`, `website_forum`, `mrp` | `ce/addons/point_of_sale/models/pos_preset.py:50`<br>`ce/addons/point_of_sale/models/pos_payment_method.py:113`<br>`ee/whatsapp/models/whatsapp_account.py:76`<br>`ce/addons/website_forum/models/forum_forum.py:227`<br>`ce/addons/mrp/models/mrp_workcenter.py:285` | Per-record counts on small configuration tables (POS presets and payment methods, WhatsApp accounts, forums, work centers) | The loop is N+1, but N is the number of configuration records, which is normally tens at most. | None needed; see 12.6. Fix opportunistically with `_read_group`. | confirmed |
| P-68 | Low | `auth_totp`, `auth_passkey` | `ce/addons/auth_totp/models/res_users.py:224`<br>`ce/addons/auth_passkey/models/auth_passkey_key.py:55` | One raw `SELECT` per record in `_compute_totp_secret` and `_compute_public_key` | The raw SQL avoids the ORM access rules on a secret column. It costs a query per user or key. | A single `SELECT id, col WHERE id = ANY(%s)` before the loop. | confirmed |
| P-69 | Low | `web_studio` | `ee/web_studio/controllers/main.py:278` | `ir.ui.view.search` per extra model inside `create_new_menu` | Studio-only route, bounded by the models in the new app. | One search with `model in extra_models.mapped("model")`. | confirmed |
| P-70 | Low | `website`, `web` | `ce/addons/website/static/src/components/dialog/page_properties.js:185`<br>`ce/addons/web/static/src/views/view_dialogs/export_data_dialog.js:149` | JS: `await orm.call("website.page","clone_page")` inside a `for` loop (serial round trips per duplicated page); `onWillStart` with three sequential RPCs in the export dialog | Serial round trips add latency per page or per dialog opening. | `Promise.all` for independent calls, or one server method that clones N pages. | confirmed |
| P-71 | Low | `account_reports` | `ee/account_reports/models/account_tax.py:72` | `res.company.search([])` and a partner filter per company in `_compute_fiscal_position_completion` | Loads every partner's fiscal position property for each company of the tax unit, in a compute. | Limit the search to the own companies of the tax unit instead of every company. | confirmed |
| P-72 | Low | `data_cleaning` | `ee/data_cleaning/models/data_merge_group.py:52` | `browse(record_ids).read(fields)` per group in `_compute_similarity` | One read per duplicate group. A read of the whole group is needed for the similarity, so the cost is inherent; it only matters for very large groups. | Cap the number of records read per group. | confirmed |
| P-73 | Medium | `website_slides` | `ce/addons/website_slides/models/slide_channel.py:96`<br>`ce/addons/website_slides/models/slide_channel.py:104` | Nine stored computed fields (`nbr_*`, `total_*`) share one `_compute_slides_statistics` depending on `slide_ids` | Any change to a slide (a view count, a vote) marks the channel for recompute of all nine fields. Interactive member and visitor traffic therefore writes to `slide.channel`. | Keep view/vote counters off the stored recompute path (separate compute, or SQL increment). | confirmed (design read; recompute load not measured) |

#### 12.4.1 High-rated modules and what drives the rating

| Module | Score | Main drivers (scanner counts) | Entries |
|---|---|---|---|
| `account` | 106.5 | orm_loop interactive: 15; stored_wide_depends field: 16; orm_loop helper: 40; stored_dotted_depends field: 46 | P-07, P-08, P-09, P-10, P-51, P-52 |
| `base` | 64.4 | orm_loop interactive: 8; sql_loop helper: 23; orm_loop helper: 25; write_loop helper: 49 | P-05, P-37, P-42, P-66 |
| `stock` | 57.9 | orm_loop interactive: 10; write_loop helper: 82; orm_loop helper: 23; stored_dotted_depends field: 25 | P-01, P-50 |
| `point_of_sale` | 47.5 | orm_loop interactive: 10; orm_loop helper: 17; search_all interactive: 2; write_loop helper: 22 | P-03, P-11, P-67 |
| `mrp` | 45.2 | orm_loop interactive: 11; write_loop helper: 42; stored_dotted_depends field: 13; orm_loop helper: 6 | P-49, P-67 |
| `website` | 38.7 | orm_loop interactive: 4; orm_loop helper: 19; search_all interactive: 2; write_loop helper: 24 | P-14, P-16, P-17, P-28, P-65, P-70 |
| `odoo` | 36.0 | sql_loop helper: 29; flush_loop helper: 8; sleep helper: 6; commit helper: 10 | none: by design, see 12.6 |
| `mail` | 35.4 | orm_loop interactive: 4; search_nolimit interactive: 38; orm_loop helper: 15; write_loop helper: 34 | P-12, P-15, P-20, P-42 |
| `website_slides` | 35.1 | orm_loop interactive: 5; stored_wide_depends field: 9; stored_dotted_depends field: 21; search_nolimit interactive: 27 | P-73 |
| `web_studio` | 27.0 | orm_loop interactive: 5; orm_loop wizard: 10; write_loop interactive: 4; search_nolimit interactive: 19 | P-24, P-62, P-69 |

#### 12.4.2 Medium-rated modules (scanner-only)

These modules have a Medium score and no hand-confirmed entry unless one is listed. The drivers are scanner counts. Treat them as **scanner-only**: the hits may be bounded loops or wizard computes.

| Module | Tree | Score | Main drivers | Entries |
|---|---|---|---|---|
| `pos_urban_piper` | ee | 22.3 | orm_loop interactive: 5; sudo_loop interactive: 15; search_nolimit interactive: 10 | scanner-only |
| `account_reports` | ee | 22.3 | orm_loop interactive: 2; orm_loop helper: 14; sql_loop interactive: 1 | P-21, P-71 |
| `whatsapp` | ee | 20.1 | orm_loop interactive: 5; write_loop interactive: 3; orm_loop helper: 5 | P-67 |
| `mrp_plm` | ee | 19.9 | orm_loop interactive: 4; orm_loop helper: 9; stored_wide_depends field: 2 | scanner-only |
| `product` | ce/addons | 19.5 | orm_loop interactive: 3; search_all interactive: 1; stored_dotted_depends field: 9 | P-02, P-06, P-16 |
| `hr_contract_salary` | ee | 18.4 | search_all interactive: 6; orm_loop interactive: 1; search_nolimit interactive: 18 | P-64 |
| `crm` | ce/addons | 18.2 | orm_loop interactive: 3; search_all interactive: 1; commit helper: 7 | P-04 |
| `l10n_be_hr_payroll` | ee | 17.3 | write_loop helper: 62; write_loop interactive: 9; orm_loop wizard: 11 | scanner-only |
| `hr_payroll` | ee | 17.0 | orm_loop interactive: 2; stored_dotted_depends field: 15; write_loop interactive: 4 | P-55 |
| `equity` | ee | 16.8 | orm_loop interactive: 5; search_nolimit interactive: 9; write_loop helper: 5 | scanner-only |
| `l10n_be_hr_payroll_dimona_auto` | ee | 16.8 | orm_loop interactive: 5; orm_loop helper: 3; write_loop helper: 6 | scanner-only |
| `web` | ce/addons | 16.1 | orm_loop interactive: 2; write_loop interactive: 10; orm_loop helper: 3 | P-70 |
| `hr` | ce/addons | 15.9 | orm_loop interactive: 2; search_all interactive: 1; sudo_loop interactive: 9 | P-18, P-59 |
| `l10n_ch_hr_payroll` | ee | 14.1 | write_loop helper: 39; stored_dotted_depends field: 17; orm_loop helper: 13 | scanner-only |
| `account_payment` | ce/addons | 13.8 | orm_loop interactive: 4; orm_loop wizard: 2; search_nolimit interactive: 4 | P-53 |
| `planning` | ee | 13.2 | orm_loop interactive: 2; orm_loop cron: 1; search_all cron: 1 | P-60 |
| `timesheet_grid` | ee | 13.0 | orm_loop cron: 4; orm_loop interactive: 1; search_nolimit cron: 7 | scanner-only |
| `html_editor` | ce/addons | 12.9 | orm_loop interactive: 1; write_loop interactive: 1; search_nolimit interactive: 3 | P-29 |
| `social` | ee | 12.9 | orm_loop interactive: 2; search_all interactive: 2; write_loop helper: 5 | scanner-only |
| `l10n_it_edi` | ce/addons | 12.6 | orm_loop interactive: 2; search_all interactive: 1; orm_loop cron: 1 | scanner-only |
| `website_forum` | ce/addons | 12.6 | orm_loop interactive: 2; search_all interactive: 1; search_nolimit interactive: 19 | P-67 |
| `iot` | ee | 12.2 | orm_loop interactive: 2; sleep helper: 5; write_loop interactive: 4 | scanner-only |
| `web_unsplash` | ce/addons | 12.2 | sudo_loop interactive: 1 | P-27 |
| `data_cleaning` | ee | 11.8 | orm_loop interactive: 1; search_all cron: 3; sql_loop helper: 5 | P-21, P-72 |
| `l10n_mx_edi` | ee | 11.8 | orm_loop interactive: 2; commit helper: 15; stored_dotted_depends field: 7 | scanner-only |
| `l10n_ke_edi_oscu_stock` | ee | 11.5 | orm_loop interactive: 2; orm_loop helper: 8; orm_loop cron: 1 | scanner-only |
| `l10n_fr_pdp` | ce/addons | 11.0 | stored_wide_depends field: 4; orm_loop interactive: 1; stored_dotted_depends field: 9 | scanner-only |
| `l10n_ar` | ce/addons | 11.0 | orm_loop interactive: 3; search_all interactive: 1 | scanner-only |
| `esg_csrd` | ee | 10.8 | orm_loop interactive: 3; search_nolimit interactive: 5; write_loop helper: 4 | scanner-only |
| `l10n_be_hr_payroll_fleet` | ee | 10.6 | orm_loop interactive: 3; stored_dotted_depends field: 5; sudo_loop interactive: 2 | scanner-only |
| `account_accountant` | ee | 10.5 | orm_loop interactive: 1; flush_loop helper: 4; sql_loop helper: 2 | P-21, P-54 |
| `project` | ce/addons | 10.5 | orm_loop interactive: 1; stored_dotted_depends field: 8; write_loop helper: 12 | P-57 |
| `account_peppol` | ce/addons | 10.4 | orm_loop interactive: 2; commit helper: 9; orm_loop helper: 3 | scanner-only |
| `helpdesk_stock` | ee | 10.0 | orm_loop interactive: 3; orm_loop wizard: 3; search_nolimit interactive: 2 | P-61 |
| `pos_blackbox_be` | ee | 10.0 | orm_loop interactive: 1; write_loop interactive: 3; orm_loop helper: 5 | scanner-only |
| `stock_barcode` | ee | 10.0 | orm_loop interactive: 2; search_all helper: 4; search_nolimit interactive: 8 | scanner-only |
| `lunch` | ce/addons | 9.9 | orm_loop interactive: 3; flush_loop helper: 1; sql_fmt helper: 1 | scanner-only |
| `sales_team` | ce/addons | 9.6 | search_all interactive: 3; orm_loop interactive: 1; search_nolimit interactive: 3 | scanner-only |
| `l10n_us_hr_payroll` | ee | 9.5 | orm_loop interactive: 3; search_nolimit interactive: 3; stored_dotted_depends field: 1 | scanner-only |
| `pos_enterprise` | ee | 9.4 | orm_loop interactive: 2; search_all interactive: 1; search_all helper: 2 | scanner-only |
| `survey` | ce/addons | 9.4 | orm_loop interactive: 2; stored_dotted_depends field: 6; search_nolimit interactive: 8 | scanner-only |
| `website_sale` | ce/addons | 9.4 | orm_loop interactive: 1; search_all helper: 4; sudo_loop interactive: 5 | scanner-only |
| `hr_attendance` | ce/addons | 9.2 | orm_loop interactive: 2; sudo_loop interactive: 4; orm_loop helper: 3 | scanner-only |
| `im_livechat` | ce/addons | 9.2 | search_nolimit interactive: 22; search_all interactive: 1; stored_dotted_depends field: 7 | scanner-only |
| `website_crm_partner_assign` | ce/addons | 8.9 | search_all interactive: 3; orm_loop helper: 4; write_loop helper: 8 | scanner-only |
| `l10n_au_hr_payroll_account` | ee | 8.9 | orm_loop interactive: 2; orm_loop helper: 4; orm_loop wizard: 3 | scanner-only |
| `sale_timesheet` | ce/addons | 8.8 | orm_loop interactive: 2; stored_dotted_depends field: 5; sudo_loop interactive: 3 | scanner-only |
| `loyalty` | ce/addons | 8.7 | orm_loop interactive: 2; stored_wide_depends field: 1; write_loop helper: 6 | scanner-only |
| `event` | ce/addons | 8.2 | orm_loop interactive: 1; flush_loop helper: 3; orm_loop helper: 4 | scanner-only |
| `l10n_in_hr_payroll` | ee | 8.2 | write_loop interactive: 6; stored_wide_depends field: 2; orm_loop wizard: 5 | scanner-only |

#### 12.4.3 Priority modules named in the plan

`account`, `stock`, `mrp`, `mail`, `point_of_sale`, `web_studio`, `l10n_be_hr_payroll`, `product`, `sale`, `purchase`, `hr`, `crm`, `website`, `website_sale`, `project`, `base`, `spreadsheet*`, `hr_payroll*`, `l10n_*` and `documents*` were checked by listing every interactive-path hit (compute, onchange, route, controller) and opening the repeated-per-record ones. Result: `account`, `stock`, `mrp`, `point_of_sale`, `product`, `sale`, `purchase`, `hr`, `project`, `website`, `base`, `web_studio` and `hr_payroll` have entries above. `mail`, `crm`, `website_sale`, `documents*` and `l10n_be_hr_payroll` have only bounded or by-design hits (12.6) plus the earlier P-04, P-12, P-15 and P-18. `spreadsheet*`, `documents*` and `l10n_*` (other than the payroll and EDI modules in 12.4.2) have no hit above Low in Python.

### 12.5 Cross-cutting design patterns

**1. Per-record query in a `_compute_*`**

* Hits: 268 in 135 modules. Largest: `account` 15, `mrp` 11, `stock` 10, `point_of_sale` 10, `base` 8, `whatsapp` 5, `website_slides` 5, `web_studio` 5.
* Why: N+1: one query per record when the field is read for a list, an export or a batch create.
* Shared fix: Read all records with one `_read_group` over `self.ids` (or hoist a company-level search out of the loop with `grouped("company_id")`), then assign from a dict.
* Examples: P-01 to P-04, P-07, P-09, P-18, P-49 to P-62.

**2. `search([])` with no limit**

* Hits: 46 in 32 modules. Largest: `hr_contract_salary` 6, `website_crm_partner_assign` 3, `sales_team` 3, `website` 2, `social` 2, `point_of_sale` 2, `mail_plugin` 2, `account_edi` 2.
* Why: Loads the whole table into memory on each call; harmless for small reference tables, expensive for states, partners, products.
* Shared fix: Add a domain or `limit`; for a lookup table use `@ormcache`.
* Examples: P-11, P-13, P-59, P-64.

**3. `.commit()` inside business code**

* Hits: 201 in 79 modules. Largest: `l10n_mx_edi` 15, `base` 14, `account_peppol` 9, `account_online_synchronization` 8, `crm` 7, `l10n_my_edi` 6, `mail` 5, `l10n_vn_edi_viettel` 5.
* Why: A commit in the middle of a method breaks transaction atomicity: a later failure cannot roll the earlier work back, and the cursor stays checked out.
* Shared fix: Commit only in crons that process in batches, commit between batches, and keep the processed set bounded (`limit`) with a time budget.
* Examples: P-20 (controllers, deliberate).

**4. Batchable `write`/`create`/`unlink` in a loop**

* Hits: 1311 in 286 modules. Largest: `stock` 82, `l10n_be_hr_payroll` 62, `base` 49, `account` 47, `mrp` 42, `l10n_ch_hr_payroll` 39, `mail` 34, `website` 24.
* Why: Each call triggers its own constraint checks, recomputes and mail/tracking hooks.
* Shared fix: Collect the values and call `create(vals_list)` once; group records by the values and `write` once per group.

**5. `sudo()` inside a loop**

* Hits: 251 in 106 modules. Largest: `pos_urban_piper` 15, `account` 11, `website` 10, `hr` 9, `point_of_sale` 8, `website_slides` 7, `industry_fsm_sale` 6, `base` 6.
* Why: Each `sudo()` creates a new environment and loses the prefetch cache of the previous one, so later reads re-query.
* Shared fix: Call `sudo()` once on the recordset before the loop.

**6. Stored compute with a dotted `@api.depends`**

* Hits: 598 in 165 modules. Largest: `account` 46, `stock` 25, `website_slides` 21, `purchase` 18, `l10n_ch_hr_payroll` 17, `l10n_be_reports` 16, `hr_payroll` 15, `l10n_lu_hr_payroll` 14.
* Why: A change on a related record marks every dependent record for recompute; on one2many paths one write can fan out to many rows.
* Shared fix: Keep the dependency path as short as possible; for counters, use `_read_group` in the compute or an SQL increment.
* Examples: P-73; `account.move` amount fields; `slide.channel` statistics.

**7. Wide stored compute (8 or more depends terms)**

* Hits: 45 in 15 modules. Largest: `account` 16, `website_slides` 9, `l10n_fr_pdp` 4, `mrp_plm` 2, `l10n_in_hr_payroll` 2, `hr_payroll` 2, `hr_holidays` 2, `pos_sale` 1.
* Why: The dependency list is long enough that most writes on the model trigger the recompute.
* Shared fix: Split the compute by concern, or narrow the terms.
* Examples: `account.move` / `account.move.line` amounts, `slide.channel`, `hr.payslip.worked_days`.

**8. `cr.execute` in a loop**

* Hits: 58 in 21 modules. Largest: `base` 23, `account` 7, `data_cleaning` 5, `account_reports` 4, `documents` 2, `account_accountant` 2, `website_crm_partner_assign` 1, `sale_subscription` 1.
* Why: One round trip per iteration.
* Shared fix: Batch with `= ANY(%s)` or `UNNEST`; chunk by `cr.IN_MAX` for very large lists.
* Examples: P-21, P-22.

**9. `time.sleep` in business code**

* Hits: 24 in 11 modules. Largest: `iot` 5, `bus` 4, `l10n_my_edi` 3, `pos_iot_adam_scale` 2, `pos_blackbox_be` 2, `l10n_pl_edi` 2, `l10n_hu_edi` 2, `quality_iot` 1.
* Why: Holds a worker (or a cron thread) while idle.
* Shared fix: Poll from a cron, or return and let the client poll.
* Examples: P-19, P-39, P-40, P-43.

**10. JS patterns.** Serial RPCs (`await` in a loop, sequential `onWillStart` awaits) add latency per round trip (P-26, P-70). `setInterval` without cleanup and `t-foreach` without `t-key` are counted in 12.3 and in section 2; they are not triaged one by one.

### 12.6 Not a finding / by design

This extends section 8.

* `ce/odoo` (framework): the 29 `cr.execute` loops and the 8 `flush`/`invalidate` loops are schema creation, translation loading, registry setup and `unlink` internals. They run at install or upgrade, or are chunked with `split_every(cr.IN_MAX, ...)` (`orm/models.py:4241`, `4253`). `service/server.py` sleeps are process supervision. The rating High is volume only.
* `base`: `res_partner.py:479,487` is P-05 (real). `ir_model.py` / `ir_actions.py` computes are developer-mode screens (P-66).
* `stock/models/stock_picking.py:264` (`_compute_picking_count`) runs `_read_group` once per entry of a fixed `domains` dict (a handful of states): bounded. `stock_move.py:545` reads per distinct (warehouse, date) key, not per move: bounded. `stock_location.py:178` is documented in the code (batch reading is not possible because the field is recursive).
* `analytic/models/analytic_account.py:182,191`: `_read_group` per analytic **plan**, not per account.
* `account/models/account_bank_statement_line.py:204,226`: SQL per **journal** in `_compute_running_balance`.
* `account/models/account_account.py:23` (`_order = "code, ..."`) and `stock/models/stock_picking.py:22` (`_order = "is_favorite desc, ..."`) order on non-stored computed fields, but both models override `_order_to_sql` / `_order_field_to_sql`, so the order is translated to SQL.
* `account/controllers/portal.py:129`: the `search` sits in a lambda (flagged as a loop by the scanner) and is the iterable of a comprehension, so it runs once per call, with `limit` and `offset`.
* `website_slides/controllers/main.py:349-373`: the searches are wrapped in `tools.lazy(...)`, so they run only if the template uses them.
* `crm_lead.py:270`, `payment_provider.py:203`, `website_page.py:72`, `product_pricelist.py:277`: one `search([])` per call (not per record) on companies, currencies, websites or pricelists.
* `account/models/account_move.py:4540` (`_quick_edit_mode_suggest_invoice_date`): onchange of a single record.
* `l10n_be_hr_payroll` and `web_studio` wizards (`_compute_*` in `wizard/`): each wizard is one transient record, so the searches run once per wizard opening. They are rated as wizard hits. The `web_studio/wizard/studio_export_wizard.py` searches also run once per export.
* `whatsapp/controller/main.py:25`: one `search(limit=1)` per webhook entry; bounded by the payload.
* `website/controllers/backend.py:26`: websites are few.
* `pos_blackbox_be` `confirmation_page.js:20`: a bounded retry loop of five polls (JS).

### 12.7 Verification of this section

* **Coverage:** a script compares the module names in the four 12.3 tables with `ls` of `ce/odoo/addons`, `ce/addons` and `ee`, and the single framework row. The sets are identical and the row counts equal the directory counts (24, 646 and 793 directories, plus the framework row). Every directory under these trees has a `__manifest__.py`, so no non-module directory had to be excluded.
* **Re-count:** a script sums the per-module columns of 12.3 and compares them to the raw-count table of section 2. ORM calls in loops, `cr.execute` in loops, `.commit()` and `time.sleep` all match exactly (1,014 / 93 / 228 / 33). Section 11.1 is recomputed from `ext.py` output with the same filter as the module scan.
* **Hand check:** for all 25 new findings (P-49 to P-73, both High ones included) I opened the cited function and read the loop and the query. A script then re-read every cited `path:line` (all lines in the table) and checked that the line holds the quoted pattern; there was no mismatch. Candidates I opened and dropped, because the loop is bounded or the code is by design, are in 12.6.
* **Not confirmed:** severity for P-49 to P-73 assumes the field appears in list/kanban views where noted; data volumes are not known. P-73 is a design read, the recompute load was not measured. The Medium and Low ratings in 12.3 are scanner output only.
* **Cross-references:** every `section N` reference in this file points to an existing heading.
* No runtime profiling was done, no external request was made, and no code outside this file was changed.

