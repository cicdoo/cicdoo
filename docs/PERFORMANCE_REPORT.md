# Odoo 19.0 CE/EE performance & design scan

Scope: `/opt/odoo/ce` (`addons/`, `odoo/addons/` and the `odoo/` framework) and `/opt/odoo/ee`. This is a **generic upstream report**: it contains no customer data and no customer module is scanned. The only database-dependent part is the registry pass in 12.7, which ran on one database with 20 standard modules loaded and says so.
Date: 2026-11-22. Nature: **static analysis only** (AST and grep). Upstream code was not modified.

## 1. Executive summary

* A Python `ast` scan covered **1,464 module units** (646 in `ce/addons`, 24 in `ce/odoo/addons`, the `ce/odoo` framework as one unit, 793 in `ee`). 1,403 were scanned; the rest are test modules or the IoT box image (section 12.1). The per-module table, with a rating and a review column for every module, is **section 12**. Candidates are not defects. Every hit in a compute, onchange, route, controller, cron, SQL, commit, sleep, index or external-call path of every `High`, `Medium` and `Low` module was read (3,099 hits, section 12.7); 127 `Clean` modules were sampled. 241 new findings (P-74 to P-314) were added to P-01 to P-43 and P-49 to P-73.
* The confirmed upstream issues are mostly **per-record queries inside `_compute_*` methods** (N+1), **un-limited `search([])`**, and **`search_count(...) > 0` existence checks**. Each is small on its own. They matter on large tables or on multi-record reads (list views, exports, imports, mass actions).
* Module ratings (scanner v2, section 12.2): **15 High, 68 Medium, 528 Low, 792 Clean**, 61 not scanned. The High modules are `account`, `base`, `stock`, `point_of_sale`, `mail`, `website_slides`, `mrp`, `website`, `odoo (framework)`, `web_studio`, `account_reports`, `l10n_be_hr_payroll`, `hr_payroll`, `pos_urban_piper`, `hr`. For the framework and `base`, "High" is a volume effect (schema and module-loading loops, chunked by `IN_MAX`), not a defect (12.6).
* **External calls (section 11).** About 363 network call sites in `ce`/`ee`. **26 have no visible `timeout=`** (9 in `ce`, 17 in `ee`; some pass it through `**kwargs`, so this is an upper bound). 36 network sites sit in controllers or controller helpers.
* The scan is static. No query was timed, so severity reflects code path, data scaling and a typical deployment.

## 2. Methodology and limits

1. `scan.py` and `scan2.py` (not committed) walk every `.py` file outside `tests/`, `migrations/`, `demo/`, `iot_drivers/` and `test_*`. They flag ORM calls inside `for`/`while`/comprehensions, `cr.execute` in loops or with string formatting, `search([])` without `limit`, `search_count(...) cmp`, `len(search(...))`, `.commit()` and `time.sleep`. `scan2.py` then restricts to `_compute*`, `@api.depends`, onchange, `@route`, controller and `_cron*` functions.
2. Grep scans over JS/XML for `setInterval`, `t-foreach` without `t-key`, and RPC awaits inside `for`.
3. Hand review of the sites listed in sections 3, 11 and 12, then ranking by frequency, data size and whether the path is interactive.
4. External-call scan (section 11): `ext.py` (not committed), an AST walk over `ce` and `ee`, skipping `tests/`, `migrations/`, `upgrades/`, `demo/`, `static/`, `iot_drivers/` and `test_*`.
5. **Module-by-module scan (section 12), pass 1:** `modscan.py` (not committed) makes one AST pass per module over `ce/addons`, `ce/odoo/addons`, `ce/odoo` and `ee`, tags each hit by reachability (compute/depends, onchange, `@route` or controller file, cron, wizard, helper) and writes counts per module. A grep pass over each module's `static/` finds JS and XML patterns.
6. **Module-by-module scan, pass 2 (this round):** `modscan2.py` (not committed) adds the per-category checks below and writes `modules2.json` with the count, file and line of every hit. `rate2.py` turns pass 1 and pass 2 into the rating, and `gen.py` produces the tables, so no number in section 12 is typed by hand.

**Checks added in pass 2, by category** (each is an AST or text check per module; the registry pass is separate):

| Category | Checks |
|---|---|
| ORM and N+1 | loop calls to a same-module helper that runs an unbounded `search`/`search_count`/`_read_group` (one call deep); `mapped("a.b.c")` with two or more dots and `mapped(lambda)` in loops; `filtered(lambda)` with three or more attribute hops in loops; per-record `create`/`write`/`unlink` in loops (pass 1) |
| Computes | stored computes with a one2many/many2many first hop in `@api.depends`; non-stored computes (without `search=`) used in `_order` or in a search domain of the same class; ORM calls per record inside `_compute*` |
| SQL and indexes | `Many2one`/`Char`/`Date`/`Datetime` fields used in `_order` or in a search / `_read_group` domain literal of the same class, compared with their `index=` setting; `cr.execute` with `LIKE '%...'`; domain tuples with a leading `%` wildcard |
| Controllers and cron | `@route` handlers with `search`/`search_read` without `limit`; `sudo()` in loops in routes; cron methods (named `_cron*` or called from an `ir.cron` `code` field in the module XML) with `search` without `limit`; `.commit()` in cron |
| JS and XML | `setInterval` in a file with no `clearInterval`; `forEach(async ...)` with RPC awaits; `t-foreach` without `t-key`; serial RPC `onWillStart`; `searchRead` without `limit`; `act_window` records with `limit` of 500 or more or a leading-wildcard `ilike` domain |
| External | `/tmp/extscan/ext.py` re-run unchanged (identical output to the previous round; customer-repository paths are filtered out) |
| Registry pass | the Odoo shell (`odoo shell --no-http`) with a read-only script on the loaded registry: stored many2one without `index`, `_order` on non-stored or unindexed fields, `ir.rule` domains with dotted paths or `child_of`/`parent_of`. **It sees installed modules only** (here 20 modules and 75 models), so for every other module the AST checks above are the only source; 12.7 records which source each result used |


Limits:
* **No runtime profiling.** The only input that depends on a database is the registry pass (12.7, 20 standard modules). Row counts, call frequency and real latencies are not known. Severity is a judgement from the code path.
* The AST scan treats the body of a `for`/`while`/comprehension (and lambdas) as "inside the loop". The iterable of a `for` and the first iterable of a comprehension are not counted. Many remaining hits are still false positives (a loop over companies, a loop over a fixed dict, a wizard with one record). That is why raw counts are far above confirmed findings.
* `browse` in a loop is counted separately and is not an ORM query. `re.search` is excluded.
* The counts of `.filtered(lambda` (about 2,800 in CE and 2,100 in EE) are not a finding: they are in-memory operations. They only matter on very large recordsets.
* **What "exhaustive" covers here, and what it does not.** Every module in the four trees went through every check above. Reading is by tier (12.1): all hits in `High`/`Medium` modules in compute, onchange, route, controller, cron, SQL, commit, sleep, index and external-call paths were hand-read; for `Low` modules the hits in those paths and the top hit; for `Clean` modules a sample. Hits that are counted only and not read: loop `write`/`create`/`unlink`, `sudo()` in loops, `browse` in loops, `filtered(lambda)`, loop ORM calls in helper methods whose caller is not resolved, and wizard computes. Nothing was profiled or timed, no module was installed, and unresolved caller chains stay unresolved.
* The registry pass cannot see modules that are not installed in the database it ran on. Index and ordering findings for those modules come from the AST check, which matches field names inside one class only (inherited and related fields are not followed).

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
| &nbsp;&nbsp;of which in `_compute*` (per record) | 165 | 8 | 0 | 160 | 333 |
| loop call to a same-module helper that does an unbounded `search`/`read_group` (pass 2, one call deep) | 371 | 50 | 18 | 234 | 673 |
| `mapped("a.b.c")` with 2+ dots or `mapped(lambda)` in a loop | 34 | 0 | 0 | 18 | 52 |
| `filtered(lambda)` with 3+ attribute hops in a loop | 204 | 2 | 1 | 208 | 415 |
| stored compute with a one2many/many2many first hop in `@api.depends` | 137 | 0 | 0 | 64 | 201 |
| non-stored compute without `search=` used in a domain of the same class | 7 | 0 | 0 | 5 | 12 |
| unindexed Many2one/Char/Date/Datetime in `_order` (same class) | 102 | 17 | 0 | 75 | 194 |
| unindexed Many2one/Date/Datetime in a search domain literal (same class) | 191 | 5 | 0 | 193 | 389 |
| leading-wildcard `like` in a domain, in SQL or in an `act_window` domain | 1 | 0 | 0 | 6 | 7 |
| `@route` with `search` without `limit` | 252 | 0 | 0 | 177 | 429 |
| `@route` with `search_read` without `limit` | 14 | 0 | 0 | 9 | 23 |
| `sudo()` in a loop inside a route | 24 | 0 | 0 | 25 | 49 |
| cron method with `search` without `limit` | 79 | 1 | 0 | 106 | 186 |
| cron method with `.commit()` | 7 | 0 | 1 | 14 | 22 |
| JS `setInterval` in a file without `clearInterval` | 4 | 0 | 0 | 4 | 8 |
| JS `forEach(async ...)` with RPC awaits | 0 | 0 | 0 | 0 | 0 |
| `act_window` with `limit` of 500 or more | 0 | 0 | 0 | 0 | 0 |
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
* Foreign keys: Odoo does not index `create_uid`/`write_uid` and does not index many2one columns unless `index=` is set. That is not a defect by itself. It matters only when you filter or `ORDER BY` such a column on a large table. Add `index=True` (or `index="btree_not_null"`) through an override on the fields you filter or group by in reports.
* **Index checks (this round).** AST pass over every module, comparing `Many2one`/`Char`/`Date`/`Datetime` fields used in `_order` or in a search domain literal of the same class with their `index=` setting: 194 unindexed fields in `_order` and 389 unindexed Many2one/Date/Datetime fields in search domains. Most are small tables or bounded searches; the ones read by hand and kept are in 12.4 (search for "index"). The registry pass (installed modules only, 12.7) found 56 stored many2one fields without an index and 34 `_order` entries on unindexed or non-stored fields, almost all on small `ir.*`/`res.*` tables.
* **`ir.rule` domains.** Rules that need a sub-select (dotted path, `any`, `child_of`) cost a join on every read of the governed model. The registry pass flagged 5 installed rules; the AST/XML text check of the sampled modules found four more (P-312 to P-314). The rules on `res.partner` and `res.partner.bank` (`child_of` on companies) are by design (12.6).
* If the `pg_trgm` extension is available in the target database, `ilike` search on large `name` fields benefits from `index="trigram"`.

## 6. Computes, stored fields and controllers

* 268 loop-ORM hits sit in interactive paths, mostly computes. The confirmed High ones are P-01 to P-06, P-49 and P-50.
* Controllers and routes: no `time.sleep` in HTTP request paths other than `iot_drivers` (excluded). The three `cr.commit()` calls in controllers (P-20) are deliberate. `bus/has_missed_notifications` was flagged but searches by primary key, so it is fine.
* `project/controllers/portal.py:398` uses `search_count(..., limit=1)` correctly.
* Non-stored computes used in a domain of the same class without a `search=` method: 12 hits (12.3). `_order` on a non-stored compute: 3 hits (12.6).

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

1. **Before using a module on a real database**, load-test the compute and cron paths that are High here (P-01 to P-06, P-49, P-50, P-74, P-75) with a realistic volume (for example 100k products, 50k pickings, 20k subscriptions). Profile with `--dev=profile` or `pg_stat_statements`.
2. Add overrides for the cheapest fixes first: P-12, P-13, P-15, P-16 (`limit=1`), then P-02, P-03, P-06, P-49 and P-50 (`_read_group` or a hoisted search).
3. Bound the unbounded crons first (`search` without `limit`, commit per record): the Medium rows of 12.4 whose pattern says cron (12.5 pattern 11). Then add `index=True` through an override for any FK or date you filter on in your own reports (section 5).
4. Re-run the scans after each upgrade, and review only the hits in compute, controller and cron paths.
5. Front end: the scan now flags `setInterval` without any `clearInterval` in the file and `forEach(async)` with RPC. Confirm the flagged files in 12.3 with a real parser before acting; `t-foreach` without `t-key` is counted only.
6. Re-run this scan after each Odoo update.
7. **External calls (section 11), in order:** (a) controller rows first: P-27, P-28, P-29, P-31 (Instagram controller), P-35; add `timeout=(connect, read)` through an override or a patch to Odoo; (b) button and compute rows P-32, P-34, P-37, P-39; (c) review the remaining P-30 to P-43 before enabling `payment_*`, `delivery_*`, `social_*` or `l10n_*` EDI modules; (d) set `mail_notify_force_send = False` where mail volume is high (P-42).
8. **High-risk modules from section 12:** work through the 12.4 list in score order, starting with `account`, `stock`, `mrp`, `mail` and `point_of_sale`, and apply the shared fixes of 12.5.

## 10. Verification performed

* Opened and read the surrounding code for P-01, P-02, P-03, P-04, P-05, P-06, P-07, P-08, P-13, P-14, P-15, P-17, P-20, P-23, `sequence_mixin.py`, `bus/controllers/main.py` and `project/controllers/portal.py`. This is well over 10% of the High findings. One flagged site (`bus/controllers/main.py:19`) was a false positive, and `project/controllers/portal.py:398` is already correct.
* The other entries (P-09, P-11, P-12, P-16, P-18, P-19, P-21, P-22, P-24 to P-26) were identified from the scan output and the matching source line only. They were not read in full or timed, so treat them as likely, not confirmed.
* This round (module-by-module review): see 12.7 for what was hand-read, what was sampled, and what was only counted.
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


**Review depth by rating (what was actually read).** "Hand-read" means a reviewer opened the enclosing function of the hit (source excerpt per hit, the real file when the excerpt was not enough) and gave a verdict: confirmed, likely, bounded (real pattern, small N) or false positive. I then re-opened the cited line of every finding before it went into 12.4, and the function body of every new High finding and of a subset of the Medium ones (12.7).

| Rating | Modules | Review depth | Modules with hits read | Hits read |
|---|---|---|---|---|
| High | 15 | every hit in compute, onchange, route, controller, cron, SQL, commit, sleep, index and external-call paths | 15 | 949 |
| Medium | 68 | same as High | 68 | 1,006 |
| Low | 528 | same paths, and the top hit when the module has none of them | 428 | 1,144 |
| Clean | 792 | sample of 5% of the modules without controllers, cron or `ir.rule`, plus every Clean module with a controller, a cron or an `ir.rule` (code read for routes, cron methods, rules and obvious model patterns) | 127 | · |
| Not scanned | 61 | none | · | · |

* The **Review** column of 12.3 shows the depth per module and, in brackets, the reviewer verdicts as confirmed / likely / bounded / false positive. A module marked `scanner-only` has counts but no hit was read.
* The reviewers are sub-agents that read one pack of hit excerpts each; their verdicts are a second reading, not a measurement. Severity of a finding comes from my reading of its code path, table size and typical deployment.

### 12.2 Rating rule

Each scanned module gets a score from its counted hits (pass 1 and pass 2), weighted by reachability. A module with a score of 0 is **Clean**. The score ranks candidates; it is not a defect count. The ratings of the previous round were scanner-only and are superseded by this one.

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

Pass-2 weights (added to the score above): `orm_helper_loop` 0.25, `mapped_chain_loop` 0.5, `mapped_lambda_loop` 0.25, `filtered_chain_loop` 0.05, `idx_order_unindexed` 0.3, `idx_domain_unindexed` 0.3, `stored_x2many_depends` 0.5, `cron_unbounded` 0.5, `route_search_nolimit` 0.1, `route_searchread_nolimit` 0.5, `route_sudo_loop` 0.1, `js_interval_nocleanup` 0.5, `compute_in_domain_nosearch` 1, `like_leading_wildcard` 0.5, `sql_like_wildcard` 1, `js_async_foreach_rpc` 0.5, `xml_big_limit` 0.5, `xml_like_domain` 0.5. The registry pass adds no weight (it covers installed modules only and would make the rating depend on the database it ran on); its results are in 12.7.

**Rating:** High = score 25 or more; Medium = 8 to under 25; Low = above 0 and under 8; Clean = 0 (no counted hit). The score measures candidates, not confirmed defects. Confirmed defects are the P-IDs in the last column.

Distribution: High 15, Medium 68, Low 528, Clean 792, Not scanned 61.

### 12.3 Tables

Columns (each cell is `a/b/c/...`; "·" = 0; all values are generated from `modules.json` and `modules2.json`):

* **ORM** = loop ORM calls interactive / wizard / cron / helper, then helper-call loops (pass 2), `mapped` chains or lambdas in loops, `write`/`create`/`unlink` in loops, `sudo()` in loops, then `search([])` without `limit` interactive-or-wizard / cron-or-helper.
* **SQL and index** = `cr.execute` in loops / formatted `cr.execute` / unindexed field in `_order` / unindexed field in a domain / leading-wildcard `like`.
* **Compute** = stored computes with a dotted `@api.depends` / with 8 or more terms / with a one2many or many2many first hop / `_order` on a non-stored compute / non-stored compute in a domain without `search=`.
* **Controller and cron** = `@route` `search` without `limit` / `@route` `search_read` without `limit` / `sudo()` in a route loop / cron `search` without `limit` / `.commit()` / `time.sleep`.
* **JS and XML** = `setInterval` / `setInterval` in a file without `clearInterval` / RPC `await` in a `for` / serial `onWillStart` / `searchRead` without `limit` / `t-foreach` without `t-key` / `act_window` limit of 500 or more / `forEach(async)` with RPC.
* **External** = network calls with no visible `timeout=` (section 11). **Review** = depth and reviewer verdicts (12.1). **Findings** = P-IDs.

#### 12.3.1 `ce/odoo` (framework, one row): 1 rows

| Module | Rating | Score | ORM | SQL and index | Compute | Controller and cron | JS and XML | External | Review | Findings |
|---|---|---|---|---|---|---|---|---|---|---|
| `odoo` | High | 40.5 | ·/·/·/7/18/·/22/6/·/3 | 29/7/·/·/· | · | ·/·/·/·/11/7 | · | 4 | hand-read: 69 (0/0/50/19) | P-05, P-37, P-42 |

#### 12.3.2 `ce/odoo/addons`: 24 rows

| Module | Rating | Score | ORM | SQL and index | Compute | Controller and cron | JS and XML | External | Review | Findings |
|---|---|---|---|---|---|---|---|---|---|---|
| `base` | High | 84.1 | 8/·/·/25/50/·/49/35/·/9 | 23/6/17/5/· | 6/·/·/·/· | ·/·/·/1/14/· | · | 4 | hand-read: 122 (0/7/53/62) | P-05, P-37, P-42, P-66, P-187, P-188 |
| `test_access_rights` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_action_bindings` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_assetsbundle` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_auth_custom` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_convert` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_converter` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_data_module` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_data_module_install` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_http` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_inherit` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_inherit_depends` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_inherits` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_inherits_depends` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_lint` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_main_flows` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_mimetypes` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_orm` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_read_group` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_rpc` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_search_panel` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_testing_utilities` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_translation_import` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_uninstall` | Not scanned (test module) | · | · | · | · | · | · | · | · | |

#### 12.3.3 `ce/addons`: 646 rows

| Module | Rating | Score | ORM | SQL and index | Compute | Controller and cron | JS and XML | External | Review | Findings |
|---|---|---|---|---|---|---|---|---|---|---|
| `account` | High | 138.5 | 15/5/·/40/63/1/47/58/·/1 | 9/3/4/9/· | 46/16/22/2/· | ·/·/·/·/2/· | · | · | hand-read: 146 (0/3/107/36) | P-07, P-08, P-09, P-10, P-51, P-52, P-158, P-159 |
| `account_add_gln` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_check_printing` | Low | 0.1 | ·/·/·/·/·/·/1/4/·/· | · | · | · | · | · | scanner-only |  |
| `account_debit_note` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_edi` | Low | 7.8 | ·/·/·/·/3/·/5/7/2/2 | · | 2/·/1/·/· | ·/·/·/1/1/· | · | · | hand-read (top hits): 8 (0/1/7/0) | P-191 |
| `account_edi_proxy_client` | Low | 0.2 | · | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_edi_ubl_cii` | Low | 3.4 | ·/·/·/10/3/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 3 (0/0/0/3) |  |
| `account_fleet` | Low | 0.4 | · | · | 2/·/·/·/· | · | · | · | scanner-only |  |
| `account_payment` | Medium | 17.0 | 4/2/·/·/·/·/2/5/·/1 | · | ·/·/·/·/3 | 2/·/·/·/·/· | · | · | hand-read: 9 (0/0/9/0) | P-53 |
| `account_payment_interco` | Low | 0.2 | ·/·/·/·/·/·/1/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `account_peppol` | Medium | 13.3 | 2/·/·/3/1/·/3/4/·/1 | 1/·/1/1/· | · | ·/·/·/4/9/· | · | · | hand-read: 19 (0/0/18/1) |  |
| `account_peppol_advanced_fields` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_peppol_response` | Low | 1.3 | ·/·/·/·/1/·/1/1/·/1 | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `account_qr_code_emv` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_qr_code_sepa` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_tax_python` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_test` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_update_tax_tags` | Low | 0.3 | · | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `analytic` | Medium | 8.8 | 2/·/·/3/4/1/1/1/·/· | ·/·/·/1/· | 1/·/·/·/· | · | ·/·/·/·/·/1/·/· | · | hand-read: 8 (0/0/7/1) |  |
| `api_doc` | Low | 2.3 | ·/·/·/·/·/·/·/·/1/· | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 3 (0/2/1/0) | P-63 |
| `attachment_indexation` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `auth_ldap` | Low | 1.0 | · | · | · | · | · | 1 | hand-read (top hits): 1 (0/1/0/0) | P-38 |
| `auth_oauth` | Low | 3.3 | ·/·/·/·/·/·/·/1/·/· | ·/·/1/1/· | · | ·/1/·/·/1/· | · | · | hand-read (top hits): 4 (0/0/4/0) | P-20 |
| `auth_passkey` | Low | 3.1 | ·/·/·/·/·/·/1/·/·/· | 1/·/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) | P-68 |
| `auth_passkey_portal` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `auth_password_policy` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `auth_password_policy_portal` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `auth_password_policy_signup` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `auth_signup` | Low | 2.1 | ·/·/·/·/·/·/1/5/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) | P-20 |
| `auth_timeout` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `auth_totp` | Low | 3.9 | · | 2/·/·/·/· | 2/·/·/·/· | · | · | · | hand-read (top hits): 2 (0/0/2/0) | P-68 |
| `auth_totp_mail` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `auth_totp_portal` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `barcodes` | Low | 0.5 | ·/·/·/·/1/·/·/·/·/· | · | · | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `barcodes_gs1_nomenclature` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `base_address_extended` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `base_automation` | Low | 4.1 | ·/·/·/·/1/·/1/10/·/1 | · | · | 1/·/·/3/·/· | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 6 (0/0/6/0) |  |
| `base_geolocalize` | Low | 2.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | 2 | hand-read (top hits): 2 (0/2/0/0) | P-30 |
| `base_iban` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `base_import` | Low | 0.9 | ·/·/·/1/2/·/·/·/·/· | · | · | · | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `base_import_module` | Low | 5.2 | 1/·/·/4/·/·/7/6/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `base_install_request` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `base_setup` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `base_sparse_field` | Low | 0.5 | · | 1/·/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `base_vat` | Low | 3.2 | 1/·/·/·/·/·/·/·/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/1/1/0) | P-198 |
| `board` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `bus` | Low | 4.0 | · | 1/·/·/·/· | · | ·/·/·/·/1/4 | 4/·/·/·/·/·/·/· | · | hand-read (top hits): 6 (0/0/3/3) | P-23 |
| `calendar` | Medium | 8.4 | ·/·/·/·/6/·/9/7/·/· | ·/1/·/1/· | 1/1/·/·/· | 10/·/·/·/·/· | ·/·/·/·/·/1/·/· | · | hand-read: 18 (0/0/16/2) |  |
| `calendar_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `certificate` | Low | 1.2 | ·/·/·/·/2/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `cloud_storage` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `cloud_storage_azure` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `cloud_storage_google` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `cloud_storage_migration` | Low | 1.7 | · | 1/·/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `contacts` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `crm` | Medium | 21.6 | 3/2/·/4/9/·/10/1/1/2 | 1/1/·/2/· | 4/·/·/·/· | ·/·/·/1/7/· | · | · | hand-read: 24 (0/4/18/2) | P-04, P-81, P-181 |
| `crm_iap_enrich` | Low | 1.8 | ·/·/·/2/·/·/4/·/·/· | · | · | ·/·/·/1/1/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `crm_iap_mine` | Low | 3.4 | 1/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `crm_livechat` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `crm_mail_plugin` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `crm_sms` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `data_recycle` | Low | 2.8 | ·/·/·/1/1/·/3/3/·/1 | · | · | ·/·/·/1/2/· | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `delivery` | Low | 2.0 | ·/1/·/3/·/·/2/·/·/· | ·/·/1/·/· | 2/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_mondialrelay` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `delivery_stock_picking_batch` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `digest` | Low | 2.4 | ·/·/·/1/·/·/·/2/·/· | ·/·/·/1/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `event` | Medium | 11.4 | 1/·/·/4/7/·/4/·/·/· | ·/·/2/1/· | 3/·/·/·/· | 1/·/·/1/3/· | · | · | hand-read: 16 (0/1/11/4) | P-204 |
| `event_booth` | Low | 0.8 | ·/·/·/·/·/·/1/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `event_booth_sale` | Low | 0.5 | ·/·/·/·/·/·/2/4/·/· | ·/1/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `event_crm` | Low | 4.5 | ·/·/1/·/5/·/4/·/·/· | ·/·/·/1/· | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 8 (0/0/7/1) |  |
| `event_crm_sale` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `event_product` | Low | 0.3 | · | ·/1/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `event_sale` | Low | 2.5 | ·/2/·/·/·/·/1/·/·/· | ·/1/·/5/· | 1/·/·/·/· | · | · | · | hand-read (top hits): 5 (0/0/0/5) |  |
| `event_sms` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `fleet` | Low | 6.8 | ·/·/·/1/·/·/2/·/·/· | ·/·/9/8/· | 3/·/1/·/· | · | · | · | hand-read (top hits): 18 (0/0/14/4) |  |
| `gamification` | Medium | 15.8 | ·/·/·/14/12/·/6/1/·/4 | 1/·/5/9/· | 1/·/1/·/· | ·/·/·/3/2/· | · | · | hand-read: 33 (0/7/26/0) | P-94, P-205, P-206 |
| `gamification_sale_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `google_account` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `google_address_autocomplete` | Low | 6.2 | 2/·/·/·/·/·/·/·/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `google_calendar` | Low | 2.4 | ·/·/·/2/1/·/6/2/·/· | ·/·/·/1/· | 1/·/·/·/· | ·/·/·/·/2/· | · | · | hand-read (top hits): 4 (0/0/2/2) |  |
| `google_gmail` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `google_recaptcha` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr` | High | 26.3 | 2/1/·/3/4/·/7/16/1/3 | ·/1/4/17/· | 9/·/2/·/· | ·/·/·/4/·/· | ·/·/·/·/1/1/·/· | · | hand-read: 35 (5/3/23/4) | P-18, P-59, P-180 |
| `hr_attendance` | Medium | 15.3 | 2/·/·/3/1/3/1/11/·/· | ·/1/1/5/· | · | 2/1/·/5/·/· | 1/·/·/·/·/·/·/· | · | hand-read: 20 (3/8/8/1) | P-96, P-97, P-209, P-210 |
| `hr_calendar` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_expense` | Medium | 8.8 | 1/·/·/2/3/·/7/6/·/· | ·/·/1/1/· | 5/1/·/·/· | ·/·/·/1/·/· | · | · | hand-read: 8 (0/4/3/1) | P-211, P-212, P-213 |
| `hr_fleet` | Low | 6.5 | 2/·/·/1/·/·/2/1/·/· | · | · | · | · | · | hand-read (top hits): 2 (0/2/0/0) | P-215 |
| `hr_gamification` | Low | 6.4 | 2/·/·/·/·/·/·/·/·/· | · | · | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 2 (0/2/0/0) | P-98 |
| `hr_holidays` | Medium | 14.5 | ·/·/·/3/6/·/6/20/·/2 | ·/1/7/9/· | 3/2/·/·/· | ·/·/·/3/·/· | ·/·/·/·/3/·/·/· | · | hand-read: 27 (0/10/6/11) | P-99, P-100, P-101, P-216 |
| `hr_holidays_attendance` | Low | 0.1 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `hr_holidays_homeworking` | Low | 0.2 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `hr_homeworking` | Low | 0.7 | ·/·/·/·/·/·/·/3/·/· | · | · | · | · | · | scanner-only |  |
| `hr_homeworking_calendar` | Low | 0.6 | · | ·/·/·/2/· | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `hr_hourly_cost` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_livechat` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `hr_maintenance` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_org_chart` | Low | 0.2 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `hr_presence` | Low | 1.5 | ·/·/·/2/·/·/·/1/·/· | · | · | ·/·/·/2/·/· | · | · | hand-read (top hits): 2 (2/0/0/0) | P-103 |
| `hr_recruitment` | Low | 7.1 | 1/1/·/1/·/·/7/1/·/· | · | 5/·/2/·/· | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 3 (0/3/0/0) | P-222, P-223 |
| `hr_recruitment_skills` | Low | 1.1 | ·/·/·/·/·/·/1/1/·/· | · | 1/·/1/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `hr_recruitment_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_recruitment_survey` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `hr_skills` | Low | 6.5 | ·/·/·/·/·/·/1/·/·/· | ·/3/4/·/· | 2/·/2/·/· | 1/·/·/4/·/· | ·/·/·/·/·/1/·/· | · | hand-read (top hits): 11 (0/1/9/1) | P-225 |
| `hr_skills_event` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_skills_slides` | Low | 0.1 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `hr_skills_survey` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `hr_timesheet` | Low | 3.4 | ·/·/·/·/·/·/2/9/·/2 | ·/·/·/1/· | 5/·/1/·/· | 2/·/·/·/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `hr_timesheet_attendance` | Low | 0.2 | · | ·/1/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `hr_work_entry` | Low | 1.9 | ·/1/·/2/·/·/·/·/·/· | ·/·/·/4/· | · | · | · | · | hand-read (top hits): 4 (0/3/1/0) | P-226 |
| `hr_work_entry_holidays` | Low | 0.6 | ·/·/·/·/·/·/·/1/·/1 | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `html_builder` | Low | 0.8 | · | · | · | · | ·/·/·/·/2/2/·/· | · | scanner-only |  |
| `html_editor` | Medium | 13.2 | 1/·/·/1/·/·/2/·/·/· | · | · | 3/·/·/·/·/· | 2/·/·/·/2/·/·/· | 2 | hand-read: 6 (0/3/2/1) | P-29, P-104 |
| `http_routing` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `iap` | Low | 0.7 | ·/·/·/·/·/·/1/4/·/1 | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `iap_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `iap_mail` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `im_livechat` | Medium | 15.9 | ·/·/·/2/2/·/8/22/1/1 | ·/·/4/1/· | 7/·/4/·/· | 22/·/·/·/·/· | 1/1/·/·/·/·/·/· | · | hand-read: 35 (0/1/13/21) | P-227 |
| `iot_base` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `iot_box_image` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `iot_drivers` | Not scanned (runs on the IoT box) | · | · | · | · | · | · | · | · | |
| `l10n_account_edi_ubl_cii_tests` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_account_withholding_tax` | Low | 4.5 | 1/2/·/·/·/·/2/·/·/· | · | 1/·/1/·/· | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_account_withholding_tax_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ae` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ae_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ae_ubl_pint` | Low | 1.0 | · | · | 5/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_anz_ubl_pint` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ar` | Medium | 11.1 | 3/·/·/·/·/·/·/·/1/· | · | · | 1/·/·/·/·/· | · | · | hand-read: 5 (0/0/5/0) |  |
| `l10n_ar_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ar_stock` | Low | 0.1 | ·/·/·/·/·/·/1/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_ar_website_sale` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_ar_withholding` | Low | 2.0 | ·/1/·/·/2/·/1/·/·/· | ·/·/3/·/· | 1/·/·/·/· | · | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `l10n_at` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_au` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bd` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_pos_restaurant` | Low | 0.2 | ·/·/·/·/1/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_be_pos_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bf` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bg` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bg_ledger` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bh` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bh_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bj` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_bo` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_br` | Low | 0.4 | ·/·/·/·/·/1/·/·/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/1/1/0) | P-108 |
| `l10n_br_sales` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_website_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ca` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cd` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cf` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cg` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ch` | Low | 0.3 | ·/·/·/·/·/·/3/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_ch_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ci` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cl` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_cm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cn` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cn_city` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_co` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_co_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cy` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cz` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_de` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008` | Low | 0.5 | · | ·/·/·/·/1 | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_din5008_expense` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008_purchase` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008_repair` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_dk` | Low | 0.1 | · | · | · | · | · | · | scanner-only |  |
| `l10n_dk_fik` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_dk_nemhandel` | Low | 7.0 | 1/·/·/1/·/·/1/2/·/1 | · | · | ·/·/·/4/4/· | · | · | hand-read (top hits): 9 (0/0/9/0) |  |
| `l10n_dk_nemhandel_response` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_dk_oioubl` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_do` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_dz` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ec` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ec_sale` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `l10n_ec_stock` | Low | 0.2 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_ee` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_eg` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_eg_edi_eta` | Low | 0.2 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_es` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_es_edi_facturae` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_es_edi_sii` | Low | 3.1 | 1/·/·/·/·/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_es_edi_tbai` | Low | 3.9 | 1/·/·/·/·/·/1/1/·/· | · | · | ·/·/·/·/3/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `l10n_es_edi_tbai_pos` | Low | 0.6 | · | ·/·/·/1/· | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_es_edi_verifactu` | Low | 2.0 | · | · | 4/·/1/·/· | ·/·/·/·/3/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `l10n_es_edi_verifactu_pos` | Low | 0.7 | · | · | 1/·/1/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_es_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_es_stock` | Low | 3.1 | 1/·/·/·/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-239 |
| `l10n_es_stock_batch` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_et` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_eu_oss` | Low | 3.4 | ·/·/·/11/·/·/6/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_fi` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fi_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fr` | Low | 0.2 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_fr_account` | Low | 0.5 | · | 1/·/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_fr_facturx_chorus_pro` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fr_hr_holidays` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fr_hr_work_entry_holidays` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_fr_pdp` | Medium | 15.6 | 1/·/·/1/4/1/7/3/·/· | ·/·/·/4/· | 9/4/·/·/· | ·/·/·/4/3/· | · | · | hand-read: 21 (0/4/17/0) | P-112 |
| `l10n_fr_pdp_penalty_rate` | Low | 0.3 | · | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_fr_pdp_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fr_pos_cert` | Low | 5.0 | 1/·/·/1/·/·/2/·/·/1 | ·/·/1/1/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `l10n_ga` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gcc_invoice` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gcc_invoice_stock_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gcc_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ge` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gf` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gn` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gp` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gq` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_gr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gr_edi` | Medium | 8.2 | ·/·/3/·/·/·/1/·/·/· | ·/·/1/·/· | 3/·/·/·/· | ·/·/·/1/2/· | · | · | hand-read: 7 (0/3/4/0) | P-113 |
| `l10n_gr_edi_e_invoo` | Low | 0.8 | ·/·/·/·/·/·/1/·/·/· | · | · | ·/·/·/·/3/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `l10n_gr_edi_e_invoo_bridge` | Low | 0.3 | ·/·/·/·/·/·/1/1/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_gt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gw` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hn` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hr_edi` | Low | 7.2 | 1/·/·/2/3/·/7/·/·/· | · | · | ·/·/·/3/2/· | · | · | hand-read (top hits): 9 (0/0/9/0) |  |
| `l10n_hr_kuna` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hu` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hu_edi` | Low | 4.7 | ·/·/·/4/1/·/7/3/·/· | · | · | ·/·/·/1/4/2 | · | · | hand-read (top hits): 8 (0/2/6/0) | P-40, P-116 |
| `l10n_hu_edi_receive` | Low | 0.8 | ·/·/·/2/1/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_id` | Low | 0.9 | ·/·/·/·/·/·/·/1/·/· | ·/·/·/1/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_id_efaktur_coretax` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `l10n_id_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ie` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_il` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_in` | Low | 5.8 | 1/2/·/·/4/·/1/1/·/· | · | 6/·/·/·/· | · | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `l10n_in_edi` | Low | 0.6 | ·/·/·/·/·/·/1/·/·/· | · | · | ·/·/·/·/2/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_in_ewaybill` | Low | 0.6 | · | · | · | ·/·/·/·/2/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_in_ewaybill_irn` | Low | 0.2 | · | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_in_ewaybill_stock` | Low | 0.7 | · | · | 1/·/1/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_in_hr_holidays` | Low | 0.6 | ·/·/·/·/·/·/3/·/·/· | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_in_pos` | Clean | 0.0 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_in_purchase_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_in_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_in_sale_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_in_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_iq` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_it` | Low | 0.2 | ·/·/·/·/1/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_it_edi` | Medium | 14.6 | 2/·/1/6/4/·/2/6/1/· | · | 1/·/·/·/· | ·/·/·/2/1/· | · | · | hand-read: 11 (0/4/7/0) | P-242, P-243 |
| `l10n_it_edi_doi` | Low | 3.6 | · | ·/·/2/3/· | 5/·/2/·/· | · | · | · | hand-read (top hits): 7 (0/0/7/0) |  |
| `l10n_it_edi_sale` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_it_stock_ddt` | Low | 0.4 | ·/·/·/·/·/·/3/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_jo` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_jo_edi` | Low | 3.5 | 1/·/·/·/·/·/·/·/·/· | · | 1/·/·/·/· | ·/·/·/·/1/· | · | · | hand-read (top hits): 2 (0/1/1/0) | P-244 |
| `l10n_jo_edi_pos` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_jp` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_jp_ubl_pint` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ke` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ke_edi_tremol` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_kh` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_km` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_kr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_kw` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_kz` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_latam_base` | Low | 2.5 | ·/·/·/1/·/·/·/·/1/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/1/1/0) | P-13 |
| `l10n_latam_check` | Low | 6.0 | 1/·/·/·/1/·/3/·/·/· | · | 7/·/2/·/· | · | · | · | hand-read (top hits): 4 (0/1/2/1) | P-246 |
| `l10n_latam_invoice_document` | Low | 3.4 | 1/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-247 |
| `l10n_lb_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lk_invoice` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lu` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lv` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ma` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mc` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ml` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mn` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_mq` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mt_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mu_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mx` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_my` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_my_edi` | Medium | 8.0 | ·/·/·/·/·/·/2/·/1/· | ·/·/1/1/· | 2/·/1/·/· | 1/·/·/·/6/4 | · | · | hand-read: 15 (0/7/8/0) | P-19, P-43, P-251, P-252 |
| `l10n_my_edi_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_my_ubl_pint` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mz` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ne` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ng` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_nl` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_no` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_nz` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_om` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pa` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pe` | Low | 0.8 | · | · | · | 4/·/·/·/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `l10n_pe_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ph` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_pk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl` | Low | 0.3 | · | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_pl_bank_verification` | Low | 0.4 | ·/·/·/·/·/1/1/3/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_pl_edi` | Low | 4.3 | ·/·/·/·/1/·/5/6/·/· | ·/·/·/1/· | · | ·/·/·/3/1/2 | · | · | hand-read (top hits): 8 (0/2/6/0) | P-40, P-120 |
| `l10n_pl_edi_batch` | Low | 5.0 | ·/·/·/·/·/·/4/·/·/2 | ·/·/1/10/· | · | ·/·/·/1/1/· | · | · | hand-read (top hits): 13 (0/0/11/2) |  |
| `l10n_pl_edi_jst` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_qa` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_re` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_cpv_code` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_edi` | Low | 6.2 | 1/·/·/·/·/·/7/6/·/· | ·/·/1/·/· | · | ·/·/·/2/4/· | · | · | hand-read (top hits): 8 (0/0/8/0) |  |
| `l10n_ro_edi_stock` | Low | 0.6 | · | · | 3/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_ro_edi_stock_batch` | Low | 0.6 | · | · | 3/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_rs` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_rs_edi` | Low | 0.3 | ·/·/·/·/·/·/1/·/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_rw` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sa` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_sa_edi` | Low | 0.3 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_sa_edi_pos` | Low | 0.1 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_sa_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sa_withholding_tax` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_se` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sg` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sg_ubl_pint` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_si` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sn` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_syscohada` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_td` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_test_pos_qr_payment` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tg` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_th` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tn` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tr` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_tr_gib_invoice_scenarios` | Low | 0.5 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_tr_nilvera` | Low | 0.3 | · | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_tr_nilvera_base_vat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tr_nilvera_edispatch` | Low | 0.7 | ·/·/·/·/·/·/2/·/·/· | ·/·/1/·/· | · | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_tr_nilvera_einvoice` | Low | 1.4 | ·/·/·/1/·/·/·/2/·/· | · | · | ·/·/·/1/2/· | · | · | hand-read (top hits): 3 (0/1/2/0) | P-254 |
| `l10n_tr_nilvera_einvoice_extended` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_tw` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_tw_edi_ecpay` | Low | 0.7 | · | · | 1/·/·/·/· | ·/·/·/·/2/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_tw_edi_ecpay_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tw_edi_ecpay_website_sale` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_tz_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ua` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ug` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_uk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_us` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_us_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_uy` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `l10n_uy_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_uz` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ve` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_vn` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_vn_edi_viettel` | Low | 1.9 | ·/·/·/·/·/·/1/2/·/· | · | · | ·/·/·/·/5/1 | · | · | hand-read (top hits): 6 (0/0/6/0) | P-19 |
| `l10n_vn_edi_viettel_pos` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_yt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_za` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_zm_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `link_tracker` | Low | 5.0 | 1/·/·/1/·/·/·/·/·/· | · | 1/·/1/·/1 | · | · | · | hand-read (top hits): 3 (1/1/0/1) | P-121, P-257 |
| `loyalty` | Medium | 9.7 | 2/·/·/1/2/·/7/2/·/· | ·/·/·/1/· | ·/1/·/·/· | 2/·/·/·/·/· | · | · | hand-read: 8 (0/2/4/2) | P-122 |
| `lunch` | Medium | 13.0 | 3/·/·/·/2/·/·/2/·/· | ·/1/2/3/· | · | 1/2/·/·/·/· | · | · | hand-read: 13 (0/7/5/1) | P-123, P-124, P-258 |
| `mail` | High | 54.8 | 4/5/·/15/39/2/35/51/·/11 | 1/·/5/7/· | 2/·/·/·/· | 32/·/1/3/6/· | 3/1/·/·/2/·/·/· | · | hand-read: 101 (0/5/55/41) | P-12, P-15, P-20, P-42, P-166, P-167, P-168, P-169 |
| `mail_bot` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | sampled (special) |  |
| `mail_bot_hr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mail_group` | Low | 3.7 | ·/·/·/·/·/·/3/3/1/· | ·/·/1/·/· | 1/·/·/·/· | 1/·/·/1/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `mail_plugin` | Low | 4.7 | ·/·/·/·/·/·/·/·/2/· | · | · | 4/·/·/·/·/· | · | · | hand-read (top hits): 6 (0/0/4/2) |  |
| `maintenance` | Low | 7.9 | 2/·/·/·/·/·/·/·/·/· | ·/·/·/1/· | 2/·/2/·/· | · | · | · | hand-read (top hits): 5 (0/2/2/1) | P-259 |
| `marketing_card` | Low | 7.8 | 2/·/·/·/2/·/1/3/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 5 (0/2/3/0) | P-125 |
| `mass_mailing` | Medium | 13.4 | 1/·/·/4/8/·/8/2/1/1 | ·/1/1/4/· | · | 4/·/·/3/1/· | · | · | hand-read: 23 (0/4/15/4) | P-126, P-127 |
| `mass_mailing_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_crm_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_event` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_event_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_event_track` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_event_track_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_sale_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_slides` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mass_mailing_sms` | Low | 1.8 | ·/·/·/·/·/·/2/1/·/· | 1/·/·/·/· | · | 5/·/·/·/·/· | · | · | hand-read (top hits): 6 (0/1/2/3) | P-261 |
| `mass_mailing_themes` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `microsoft_account` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `microsoft_calendar` | Low | 2.8 | ·/·/·/·/·/·/5/1/·/· | ·/·/·/2/· | · | ·/·/·/1/3/· | · | · | hand-read (top hits): 6 (0/2/4/0) | P-128 |
| `microsoft_outlook` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `mrp` | High | 53.9 | 11/·/·/6/5/1/44/8/·/4 | ·/·/2/3/· | 13/1/9/·/· | ·/1/·/·/·/· | · | · | hand-read: 33 (0/3/26/4) | P-49, P-67, P-79, P-164, P-165 |
| `mrp_account` | Low | 0.2 | ·/·/·/·/·/·/2/1/·/· | · | · | · | · | · | scanner-only |  |
| `mrp_landed_costs` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_product_expiry` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_repair` | Clean | 0.0 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | scanner-only |  |
| `mrp_subcontracting` | Low | 5.5 | 1/·/·/1/·/·/13/10/·/2 | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `mrp_subcontracting_account` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `mrp_subcontracting_dropshipping` | Low | 1.0 | ·/·/·/2/·/·/·/·/·/2 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `mrp_subcontracting_landed_costs` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_subcontracting_purchase` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_subcontracting_repair` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `onboarding` | Low | 0.8 | · | · | 1/·/1/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `partner_autocomplete` | Low | 0.3 | ·/·/·/1/·/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `partnership` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `payment` | Low | 5.4 | ·/2/·/·/1/·/·/6/1/1 | ·/·/·/2/· | · | 1/·/·/1/1/· | · | · | hand-read (top hits): 7 (0/2/4/1) | P-263 |
| `payment_adyen` | Low | 0.5 | ·/·/·/·/·/·/·/1/·/· | · | · | 1/·/1/·/·/· | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `payment_aps` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_asiapay` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_authorize` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `payment_buckaroo` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_custom` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `payment_demo` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_dpo` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_ecpay` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_flutterwave` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_iyzico` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_mercado_pago` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `payment_mollie` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_nuvei` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_paymob` | Low | 0.5 | ·/·/·/2/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `payment_paypal` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_payu` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_razorpay` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_redsys` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_stripe` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_toss_payments` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_worldline` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `payment_xendit` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `phone_validation` | Low | 0.3 | · | ·/1/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-130 |
| `point_of_sale` | High | 57.8 | 10/·/·/17/14/4/22/22/2/· | ·/2/2/12/· | 2/1/·/·/· | · | 5/1/·/·/4/1/·/· | · | hand-read: 46 (0/5/41/0) | P-03, P-11, P-67, P-170, P-171, P-172 |
| `portal` | Low | 3.0 | ·/·/·/·/·/·/·/4/1/1 | · | · | 3/·/·/·/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `portal_rating` | Low | 0.2 | ·/·/·/·/·/·/·/1/·/· | · | · | · | ·/·/·/·/·/1/·/· | · | scanner-only |  |
| `pos_account_tax_python` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_adyen` | Low | 0.5 | ·/·/·/1/·/·/·/1/·/· | · | · | · | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_cashdro` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `pos_cashmatic` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_discount` | Low | 0.5 | ·/·/·/·/·/·/·/1/·/2 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_dpopay` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_edi_ubl` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_event` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `pos_event_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_glory_cash` | Low | 0.2 | · | · | · | · | 1/·/·/·/·/·/·/· | · | scanner-only |  |
| `pos_hr` | Low | 0.3 | ·/1/·/·/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-266 |
| `pos_hr_restaurant` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_imin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_loyalty` | Low | 4.2 | 1/·/·/3/·/·/3/4/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-134 |
| `pos_mercado_pago` | Low | 0.6 | · | · | · | 2/·/·/·/·/· | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `pos_mollie` | Low | 0.2 | · | · | · | · | 1/·/·/·/·/·/·/· | · | scanner-only |  |
| `pos_mrp` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_online_payment` | Low | 1.4 | ·/·/·/·/4/·/·/1/·/· | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 6 (0/1/4/1) | P-267 |
| `pos_online_payment_self_order` | Low | 0.4 | · | · | 1/·/·/·/· | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `pos_pine_labs` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_qfpay` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_razorpay` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_repair` | Low | 0.2 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `pos_restaurant` | Low | 1.2 | ·/·/·/·/·/·/1/·/·/1 | ·/·/1/·/· | · | · | ·/·/·/·/·/3/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_restaurant_adyen` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_restaurant_loyalty` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_restaurant_stripe` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `pos_safaricom` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `pos_sale` | Low | 3.5 | ·/·/·/1/·/2/·/9/·/1 | · | 2/1/·/·/· | · | · | · | hand-read (top hits): 3 (0/1/2/0) | P-268 |
| `pos_sale_loyalty` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_sale_margin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_self_order` | Low | 7.0 | 1/·/·/2/6/·/5/4/·/1 | · | · | 3/·/·/·/·/· | 3/·/·/·/·/·/·/· | · | hand-read (top hits): 10 (0/4/1/5) | P-269, P-270 |
| `pos_self_order_adyen` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_self_order_pine_labs` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_self_order_qfpay` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_self_order_razorpay` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_self_order_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_self_order_stripe` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `pos_self_order_viva_com` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_stripe` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_viva_com` | Low | 0.4 | · | · | · | 1/·/·/·/·/· | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `privacy_lookup` | Low | 1.3 | ·/·/·/1/·/·/1/2/·/1 | · | 1/·/1/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `product` | Medium | 24.8 | 3/2/·/6/7/1/12/8/1/2 | ·/·/2/·/· | 9/·/5/·/· | · | ·/·/·/·/2/·/·/· | · | hand-read: 19 (0/4/15/0) | P-02, P-06, P-16, P-174, P-175, P-176 |
| `product_email_template` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `product_expiry` | Low | 0.4 | · | · | 2/·/·/·/· | · | · | · | scanner-only |  |
| `product_margin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `product_matrix` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project` | Medium | 18.6 | 1/2/·/3/16/1/12/16/·/1 | ·/1/5/2/· | 8/·/1/·/· | 6/·/1/1/1/· | ·/·/·/·/2/3/·/· | · | hand-read: 35 (0/4/26/5) | P-57, P-184, P-185, P-186 |
| `project_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_hr_expense` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_hr_skills` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_mail_plugin` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `project_mrp` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `project_mrp_account` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `project_mrp_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_mrp_stock_landed_costs` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_purchase` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-273 |
| `project_purchase_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_sale_expense` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_sms` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `project_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_stock_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_stock_landed_costs` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_timesheet_holidays` | Low | 1.5 | ·/·/·/1/3/·/5/3/·/· | · | · | · | · | · | hand-read (top hits): 3 (0/1/2/0) | P-274 |
| `project_todo` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `purchase` | Medium | 16.5 | 1/·/·/·/·/4/5/3/·/· | ·/·/6/1/· | 18/·/10/·/· | · | · | · | hand-read: 22 (0/4/18/0) | P-58, P-178, P-179 |
| `purchase_edi_ubl_bis3` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `purchase_mrp` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `purchase_product_matrix` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `purchase_repair` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `purchase_requisition` | Low | 2.2 | ·/·/·/1/1/·/3/3/·/· | ·/·/·/3/· | 2/·/·/·/· | · | · | · | hand-read (top hits): 4 (0/0/3/1) |  |
| `purchase_requisition_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `purchase_requisition_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `purchase_stock` | Low | 7.6 | ·/·/·/4/·/2/14/5/·/2 | · | 3/·/2/·/· | 1/1/·/·/·/· | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 6 (0/0/6/0) |  |
| `rating` | Low | 1.5 | ·/·/·/·/1/·/2/2/·/1 | · | 1/·/·/·/· | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `repair` | Low | 5.4 | 1/·/·/1/·/·/5/7/·/· | ·/·/·/3/· | 2/·/·/·/· | · | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `resource` | Low | 4.0 | ·/·/·/·/4/·/·/1/·/1 | ·/·/2/1/· | 4/·/2/·/· | · | · | · | hand-read (top hits): 9 (0/0/9/0) |  |
| `resource_mail` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `rpc` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `sale` | Medium | 11.8 | 1/·/·/2/·/2/1/12/·/· | ·/·/2/1/· | 7/·/7/·/· | ·/·/·/2/·/· | · | · | hand-read: 15 (0/3/11/1) | P-56, P-80, P-177 |
| `sale_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_edi_ubl` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_expense` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `sale_expense_margin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_gelato` | Low | 2.4 | ·/·/·/4/·/·/3/·/·/· | · | ·/·/·/·/1 | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_gelato_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_loyalty` | Low | 0.9 | ·/·/·/·/2/·/1/3/·/· | · | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `sale_loyalty_delivery` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_management` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `sale_margin` | Low | 0.4 | · | · | 2/·/·/·/· | · | · | · | scanner-only |  |
| `sale_mrp` | Low | 0.2 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_mrp_margin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_pdf_quote_builder` | Low | 6.7 | 1/·/·/·/·/·/3/2/·/1 | ·/·/1/·/· | · | ·/·/·/2/·/· | ·/·/·/·/·/1/·/· | · | hand-read (top hits): 5 (0/0/4/1) |  |
| `sale_product_matrix` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_project` | Low | 1.7 | ·/·/·/1/·/·/2/10/·/· | · | 4/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_project_stock` | Low | 0.3 | ·/·/·/1/·/·/1/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_project_stock_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_purchase` | Low | 0.6 | ·/·/·/1/·/·/3/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_purchase_project` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_purchase_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_service` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `sale_sms` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `sale_stock` | Low | 7.8 | 1/·/·/·/·/4/3/3/·/· | · | 4/·/2/·/· | 1/·/·/·/·/· | ·/·/·/·/2/·/·/· | · | hand-read (top hits): 8 (0/0/8/0) |  |
| `sale_stock_margin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_stock_product_expiry` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_timesheet` | Medium | 9.3 | 2/·/·/1/·/·/2/8/·/· | · | 5/·/·/·/· | 4/·/·/·/·/· | · | · | hand-read: 6 (0/3/1/2) | P-144, P-280, P-281 |
| `sale_timesheet_margin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sales_team` | Medium | 10.8 | 1/·/·/·/·/·/1/·/3/· | ·/·/·/2/· | 1/·/1/·/· | · | · | · | hand-read: 7 (0/0/7/0) |  |
| `sms` | Low | 5.8 | 1/1/·/·/·/·/4/1/·/2 | · | · | 2/·/1/·/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `sms_twilio` | Low | 1.5 | ·/·/·/2/·/·/1/·/·/· | ·/·/·/1/· | · | 3/·/·/·/·/· | · | · | hand-read (top hits): 4 (0/0/1/3) |  |
| `snailmail` | Low | 2.5 | ·/·/·/·/3/·/4/1/·/· | · | · | ·/·/·/1/2/· | · | · | hand-read (top hits): 6 (0/3/3/0) | P-283 |
| `snailmail_account` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `social_media` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet` | Low | 2.1 | ·/·/·/1/1/·/·/·/·/1 | · | · | · | 4/·/·/·/2/·/·/· | · | hand-read (top hits): 1 (0/1/0/0) | P-288 |
| `spreadsheet_account` | Low | 2.0 | ·/·/·/4/4/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 4 (0/4/0/0) | P-145 |
| `spreadsheet_dashboard` | Low | 0.5 | ·/·/·/1/·/·/·/1/·/· | · | · | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `spreadsheet_dashboard_account` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `spreadsheet_dashboard_event_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_hr_expense` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_hr_timesheet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_im_livechat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_pos_hr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_pos_restaurant` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_sale_timesheet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_stock_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_website_sale` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `spreadsheet_dashboard_website_sale_slides` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `stock` | High | 80.1 | 10/4/·/23/40/1/83/28/·/11 | ·/·/2/17/· | 25/·/11/1/· | ·/·/·/·/2/· | ·/·/·/·/4/·/·/· | · | hand-read: 84 (0/18/55/11) | P-01, P-50, P-76, P-77, P-78, P-160, P-161, P-162, P-163 |
| `stock_account` | Low | 8.0 | 1/·/·/3/2/·/6/11/·/1 | ·/·/1/2/· | · | ·/·/·/1/·/· | ·/·/·/·/·/1/·/· | · | hand-read (top hits): 7 (0/1/5/1) | P-146 |
| `stock_delivery` | Low | 3.6 | 1/·/·/·/·/·/1/2/·/· | · | 1/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `stock_dropshipping` | Low | 1.8 | ·/·/·/2/·/·/1/2/·/3 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `stock_fleet` | Low | 0.6 | ·/·/·/·/·/·/3/·/·/· | · | 1/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `stock_landed_costs` | Low | 2.0 | ·/·/·/1/1/·/3/·/·/· | ·/·/1/·/· | 2/·/1/·/· | · | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `stock_maintenance` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `stock_picking_batch` | Low | 6.8 | 1/·/·/2/4/·/4/1/·/· | ·/·/1/·/· | 2/·/2/·/· | · | · | · | hand-read (top hits): 8 (0/5/3/0) | P-147, P-292 |
| `stock_sms` | Low | 0.2 | ·/·/·/·/·/·/2/3/·/· | · | · | · | · | · | scanner-only |  |
| `survey` | Medium | 13.9 | 2/·/·/1/3/·/1/2/·/· | ·/·/·/1/· | 6/·/5/·/· | 6/·/1/·/·/· | 4/·/·/·/·/·/·/· | · | hand-read: 18 (0/1/12/5) | P-148 |
| `survey_crm` | Low | 3.0 | 1/·/·/·/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-293 |
| `test_base_automation` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_crm_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_discuss_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_event_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_html_field_history` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_import_export` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_mail` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_mail_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_mail_sms` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_mass_mailing` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_resource` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_sale_product_configurators` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_sale_purchase_edi_ubl` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_spreadsheet` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_website` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_website_modules` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_website_slides_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `theme_default` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `transifex` | Low | 1.0 | ·/·/·/·/·/·/·/·/·/1 | ·/3/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `uom` | Low | 0.8 | · | · | 1/·/·/·/· | · | ·/·/·/·/3/·/·/· | · | scanner-only |  |
| `utm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `web` | Medium | 17.9 | 2/·/·/3/3/·/12/3/·/1 | · | · | 4/·/1/·/·/· | 1/1/·/1/9/1/·/· | · | hand-read: 11 (0/1/9/1) | P-70, P-294 |
| `web_hierarchy` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `web_tour` | Low | 0.3 | · | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `web_unsplash` | Medium | 12.3 | ·/·/·/·/·/·/·/1/·/· | · | · | ·/·/1/·/·/· | · | 3 | hand-read: 4 (0/3/1/0) | P-27 |
| `website` | High | 47.5 | 4/·/·/19/15/·/27/22/2/9 | ·/·/4/5/· | · | 9/2/4/·/·/· | 5/·/1/·/4/·/·/· | 1 | hand-read: 46 (0/4/40/2) | P-14, P-16, P-17, P-28, P-65, P-70, P-82, P-182 |
| `website_blog` | Low | 7.1 | 1/·/·/1/2/·/4/·/1/· | · | · | 4/·/·/·/·/· | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 8 (0/1/7/0) | P-151 |
| `website_cf_turnstile` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_crm` | Low | 0.4 | · | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `website_crm_iap_reveal` | Low | 1.4 | ·/·/·/2/1/·/2/·/·/1 | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_crm_livechat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_crm_partner_assign` | Medium | 10.0 | ·/·/·/4/·/·/8/6/3/· | 1/·/·/·/· | 2/·/1/·/· | 5/·/·/·/·/· | · | · | hand-read: 10 (0/5/4/1) | P-152, P-296 |
| `website_crm_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_customer` | Low | 0.7 | ·/·/·/·/·/·/·/1/·/· | · | · | 2/·/1/·/·/· | · | · | hand-read (top hits): 3 (0/0/1/2) |  |
| `website_event` | Low | 5.8 | 1/·/·/3/·/·/5/6/·/· | · | · | 5/·/1/·/·/· | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 7 (0/0/5/2) |  |
| `website_event_booth` | Low | 0.4 | · | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_event_booth_exhibitor` | Low | 0.3 | · | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `website_event_booth_sale` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_event_booth_sale_exhibitor` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_event_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_event_exhibitor` | Low | 1.6 | ·/·/·/·/·/·/·/1/·/· | ·/·/1/·/· | · | 5/·/1/·/·/· | · | · | hand-read (top hits): 7 (0/1/3/3) | P-297 |
| `website_event_sale` | Low | 3.3 | 1/·/·/·/·/·/·/1/·/· | · | · | ·/·/1/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_event_track` | Low | 5.7 | ·/·/·/·/·/·/1/1/1/· | ·/·/1/1/· | 4/·/1/·/· | 5/1/·/·/·/· | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 10 (0/2/6/2) | P-153, P-298 |
| `website_event_track_live` | Low | 0.2 | · | · | · | · | 1/·/·/·/·/·/·/· | · | scanner-only |  |
| `website_event_track_live_quiz` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_event_track_quiz` | Low | 0.9 | · | · | 1/·/1/·/· | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `website_forum` | Medium | 17.6 | 2/·/·/3/5/·/4/13/1/2 | ·/·/1/·/· | 4/·/3/·/· | 19/·/·/·/·/· | ·/·/·/·/1/·/·/· | · | hand-read: 31 (0/9/20/2) | P-67, P-154, P-299, P-300 |
| `website_google_map` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_hr_recruitment` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/1/0/0) | P-302 |
| `website_hr_recruitment_livechat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_links` | Low | 0.4 | · | · | · | · | ·/·/·/·/2/·/·/· | · | scanner-only |  |
| `website_livechat` | Low | 1.1 | ·/·/·/·/·/·/1/3/·/· | · | 1/·/1/·/· | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_mail` | Low | 3.3 | 1/·/·/·/·/·/·/1/·/· | · | · | ·/·/1/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_mail_group` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_mass_mailing` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `website_mass_mailing_sms` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_partner` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_payment` | Low | 2.1 | ·/·/·/·/·/·/·/·/1/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_profile` | Low | 2.7 | ·/·/·/·/·/·/·/·/1/· | · | · | 3/·/·/·/·/· | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 4 (0/0/3/1) |  |
| `website_project` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale` | Medium | 13.5 | 1/·/·/4/4/1/2/8/·/4 | ·/2/·/2/· | 4/·/·/·/· | 8/·/3/2/·/· | ·/·/·/·/3/·/·/· | · | hand-read: 21 (0/4/17/0) | P-83, P-183 |
| `website_sale_autocomplete` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale_collect` | Low | 0.3 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `website_sale_collect_wishlist` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_sale_comparison` | Low | 0.4 | · | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_sale_comparison_wishlist` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_sale_gelato` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_sale_loyalty` | Low | 1.1 | ·/1/·/·/·/·/1/·/·/1 | ·/·/·/1/· | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `website_sale_mass_mailing` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale_mondialrelay` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale_mrp` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | sampled (special) |  |
| `website_sale_slides` | Low | 0.6 | ·/·/·/·/·/·/·/1/·/· | · | · | 3/·/·/·/·/· | · | · | hand-read (top hits): 3 (0/0/2/1) |  |
| `website_sale_stock` | Low | 0.6 | ·/·/·/·/·/·/1/1/·/· | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/1/0/0) | P-155 |
| `website_sale_stock_wishlist` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale_wishlist` | Low | 0.3 | ·/·/·/·/·/·/·/2/·/· | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `website_slides` | High | 54.2 | 5/·/·/1/4/1/2/14/1/· | ·/·/·/4/· | 21/9/20/·/2 | 19/4/5/·/·/· | 1/·/·/·/·/1/·/· | · | hand-read: 74 (0/12/49/13) | P-73, P-156, P-303, P-304, P-305, P-306, P-307, P-308 |
| `website_slides_forum` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `website_slides_survey` | Low | 2.3 | ·/·/·/·/1/·/·/3/·/· | · | 1/·/1/·/· | 4/1/·/·/·/· | · | · | hand-read (top hits): 7 (0/0/7/0) |  |
| `website_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_timesheet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |

#### 12.3.4 `ee`: 793 rows

| Module | Rating | Score | ORM | SQL and index | Compute | Controller and cron | JS and XML | External | Review | Findings |
|---|---|---|---|---|---|---|---|---|---|---|
| `account_3way_match` | Low | 0.4 | · | · | 2/·/·/·/· | · | · | · | scanner-only |  |
| `account_accountant` | Medium | 17.1 | 1/4/·/1/13/·/8/2/·/1 | 2/·/·/·/3 | 1/·/·/·/· | ·/·/·/·/1/· | ·/·/·/·/2/1/·/· | · | hand-read: 20 (1/4/6/9) | P-21, P-54, P-84 |
| `account_accountant_batch_payment` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_accountant_check_printing` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_accountant_fleet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_asset` | Medium | 8.6 | 1/·/·/2/·/3/12/2/·/· | ·/·/·/2/· | 4/·/3/·/· | · | · | · | hand-read: 9 (0/0/7/2) |  |
| `account_asset_fleet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_avatax` | Low | 1.0 | ·/2/·/·/·/·/1/·/·/· | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `account_avatax_geolocalize` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `account_avatax_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_avatax_stock` | Low | 0.2 | ·/·/·/·/·/1/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_bank_statement_extract` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_bank_statement_import` | Low | 1.6 | ·/·/·/3/2/·/1/2/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 3 (0/0/1/2) |  |
| `account_bank_statement_import_camt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_bank_statement_import_csv` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `account_bank_statement_import_ofx` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_bank_statement_import_qif` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-189 |
| `account_base_import` | Low | 1.2 | · | · | · | · | ·/·/·/1/1/·/·/· | · | scanner-only |  |
| `account_batch_payment` | Low | 3.3 | ·/·/·/·/·/·/·/1/·/· | ·/·/1/·/· | 4/·/4/·/· | · | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `account_budget` | Low | 0.8 | ·/·/·/·/1/·/·/·/·/1 | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `account_budget_purchase` | Low | 3.1 | 1/·/·/·/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-190 |
| `account_external_tax` | Low | 0.3 | ·/·/·/1/·/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_extract` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_fiscal_categories` | Low | 0.8 | · | 1/·/1/·/· | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `account_fiscal_categories_fleet` | Low | 0.5 | ·/·/·/·/·/·/·/1/·/· | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_followup` | Low | 2.8 | ·/·/·/2/·/·/1/·/·/1 | ·/·/·/2/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `account_inter_company_rules` | Low | 0.5 | ·/·/·/·/·/·/2/1/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_intrastat` | Low | 0.7 | · | ·/·/1/·/· | 2/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `account_invoice_extract` | Low | 2.0 | ·/·/·/4/2/·/2/·/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `account_invoice_extract_purchase` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_iso20022` | Low | 2.0 | ·/·/·/·/·/2/·/1/·/1 | · | 3/·/·/·/· | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `account_iso20022_account_accountant` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_loans` | Low | 2.8 | ·/·/·/·/·/·/4/·/·/· | ·/·/1/5/· | 2/·/·/·/· | · | · | · | hand-read (top hits): 6 (0/0/1/5) |  |
| `account_online_payment` | Low | 0.6 | · | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_online_synchronization` | Medium | 11.2 | 1/2/·/2/·/·/7/4/·/1 | ·/·/1/3/· | · | ·/·/·/4/8/· | · | · | hand-read: 17 (0/1/12/4) | P-192 |
| `account_reports` | High | 30.0 | 2/3/·/14/22/·/14/15/1/7 | 5/1/·/5/· | 2/·/·/·/· | 1/·/·/1/·/· | · | · | hand-read: 37 (0/0/27/10) | P-21, P-71 |
| `account_reports_cash_basis` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `account_saft` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_saft_import` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `account_sepa_direct_debit` | Low | 3.5 | ·/·/·/·/5/·/1/1/·/· | ·/·/1/4/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 11 (0/4/6/1) | P-85, P-193 |
| `account_transfer` | Low | 0.6 | · | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `account_winbooks_import` | Low | 3.3 | ·/·/·/12/·/·/2/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `accountant` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `accountant_fleet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `accountant_hr_expense` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `accountant_knowledge` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `ai` | Low | 6.6 | ·/·/·/2/1/·/9/2/·/1 | ·/·/2/1/· | · | 1/·/·/4/·/· | ·/·/·/1/1/·/·/· | · | hand-read (top hits): 9 (0/2/3/4) | P-86 |
| `ai_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `ai_app` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `ai_auto_install` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `ai_crm` | Low | 0.6 | ·/·/·/·/·/·/1/·/·/2 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `ai_crm_livechat` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `ai_documents` | Low | 0.7 | ·/·/·/·/·/·/·/1/·/· | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `ai_documents_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `ai_documents_source` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `ai_fields` | Low | 3.6 | 1/·/·/·/·/·/·/·/·/· | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `ai_knowledge` | Low | 0.3 | · | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `ai_livechat` | Low | 0.4 | ·/·/·/·/·/·/·/2/·/· | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `ai_server_actions` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `ai_website` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `ai_website_livechat` | Low | 0.4 | · | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `analytic_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `appointment` | Medium | 9.4 | 1/·/·/·/2/·/·/2/·/· | ·/·/3/·/· | 4/·/·/·/1 | 11/1/·/·/·/· | ·/·/·/·/·/1/·/· | · | hand-read: 19 (0/2/9/8) | P-194, P-195 |
| `appointment_account_payment` | Low | 0.4 | ·/·/·/·/·/·/1/1/·/· | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `appointment_crm` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | sampled (special) |  |
| `appointment_google_calendar` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `appointment_google_reserve` | Low | 5.3 | 1/·/·/·/·/·/·/4/·/1 | · | · | 4/·/1/2/·/· | · | · | hand-read (top hits): 8 (0/0/4/4) |  |
| `appointment_hr` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `appointment_hr_recruitment` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `appointment_microsoft_calendar` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `appointment_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `approvals` | Low | 4.9 | 1/·/·/·/·/1/3/·/·/· | ·/·/1/·/· | 1/·/1/·/· | · | · | · | hand-read (top hits): 4 (0/2/2/0) | P-196, P-197 |
| `approvals_purchase` | Low | 2.3 | ·/·/·/2/3/·/8/2/·/· | · | 1/·/·/·/· | · | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `approvals_purchase_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `base_automation_hr` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `contacts_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `crm_enterprise` | Low | 0.7 | ·/·/·/2/·/·/2/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `crm_enterprise_partner_assign` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `crm_helpdesk` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `crm_sale_subscription` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `currency_rate_live` | Low | 1.8 | ·/·/·/2/1/·/·/·/·/1 | ·/·/·/1/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `data_cleaning` | Medium | 15.4 | 1/·/·/3/7/·/8/2/·/3 | 5/·/1/·/· | · | ·/·/·/3/4/· | · | · | hand-read: 24 (0/8/15/1) | P-21, P-72, P-87, P-88, P-199 |
| `data_merge_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `data_merge_helpdesk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `data_merge_project` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `data_merge_stock_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `data_merge_utm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `databases` | Low | 3.0 | ·/·/·/·/·/·/8/4/·/· | ·/·/·/2/· | · | ·/·/·/2/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `databases_auth` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `delivery_bpost` | Low | 0.3 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_dhl` | Clean | 0.0 | ·/·/·/·/·/·/·/3/·/· | · | · | · | · | · | scanner-only |  |
| `delivery_dhl_rest` | Low | 0.2 | ·/·/·/·/1/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_easypost` | Low | 3.5 | ·/·/·/1/·/·/3/·/·/· | · | · | · | · | 3 | hand-read (top hits): 3 (0/2/1/0) | P-33 |
| `delivery_envia` | Low | 1.0 | ·/·/·/·/1/·/1/·/·/· | · | 3/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_fedex` | Low | 0.2 | ·/·/·/·/1/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_fedex_certified` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_fedex_rest` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_iot` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `delivery_sendcloud` | Low | 0.2 | ·/·/·/·/1/·/·/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_shiprocket` | Low | 1.5 | ·/·/·/2/·/·/4/·/·/· | ·/·/2/·/· | · | · | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `delivery_starshipit` | Low | 1.4 | ·/·/·/·/·/·/4/·/·/· | · | · | ·/·/·/·/1/1 | · | · | hand-read (top hits): 2 (0/1/1/0) | P-43 |
| `delivery_ups` | Low | 0.2 | ·/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_ups_rest` | Low | 0.2 | ·/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `delivery_usps` | Low | 3.8 | ·/·/·/3/·/·/·/·/·/· | · | · | · | · | 3 | hand-read (top hits): 3 (0/3/0/0) | P-33 |
| `delivery_usps_rest` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `digest_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents` | Low | 7.1 | ·/1/·/·/8/·/12/11/·/· | 2/·/·/·/· | 6/·/·/·/· | 3/·/·/·/·/· | ·/·/·/·/·/2/·/· | · | hand-read (top hits): 13 (0/4/5/4) | P-22, P-89, P-90, P-200 |
| `documents_account` | Low | 0.7 | ·/·/·/2/·/·/1/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-91 |
| `documents_account_peppol` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_approvals` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_fleet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_fsm` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `documents_hr` | Low | 1.4 | ·/·/·/·/·/·/2/3/·/1 | · | · | 5/·/·/·/·/· | · | · | hand-read (top hits): 5 (0/0/0/5) |  |
| `documents_hr_expense` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `documents_hr_holidays` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_hr_payroll` | Low | 0.8 | ·/·/·/·/·/·/1/2/·/· | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `documents_l10n_be_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_l10n_ch_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_l10n_hk_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_l10n_ke_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_l10n_mx_hr_payroll_account_edi` | Low | 0.1 | · | · | · | · | · | · | scanner-only |  |
| `documents_product` | Low | 0.7 | ·/·/·/·/2/·/2/·/·/· | · | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `documents_project` | Low | 0.4 | ·/·/·/·/·/·/·/4/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `documents_project_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_project_sign` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `documents_sign` | Low | 0.2 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | scanner-only |  |
| `documents_spreadsheet` | Low | 1.5 | ·/·/·/·/·/·/3/·/·/· | ·/·/·/2/· | · | 1/·/·/·/·/· | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 3 (0/0/2/1) |  |
| `documents_spreadsheet_survey` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `equity` | Medium | 18.3 | 5/·/·/·/·/·/5/·/·/1 | ·/·/1/2/· | · | 6/·/·/·/·/· | ·/·/·/·/·/1/·/· | · | hand-read: 14 (0/6/7/1) | P-92, P-201 |
| `esg` | Low | 4.8 | ·/·/·/1/·/·/4/·/·/2 | ·/1/·/·/· | 7/1/2/·/· | · | · | · | hand-read (top hits): 3 (0/1/2/0) | P-202 |
| `esg_csrd` | Medium | 13.1 | 3/·/·/1/·/·/4/4/·/· | ·/·/1/2/· | 2/·/2/·/· | 4/·/·/·/·/· | · | · | hand-read: 12 (0/2/9/1) | P-93, P-203 |
| `esg_csrd_ai` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `esg_csrd_hr` | Low | 1.1 | ·/·/·/·/3/·/·/1/·/· | · | · | ·/·/1/·/·/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `esg_csrd_hr_fleet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `esg_hr` | Low | 0.2 | ·/·/·/·/·/·/·/1/·/· | ·/1/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `esg_hr_fleet` | Low | 1.5 | ·/1/·/·/·/·/·/·/·/· | ·/·/·/4/· | · | · | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `esg_project` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `event_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `event_iot` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `event_sale_iot` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `event_social` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `frontdesk` | Low | 4.8 | 1/·/·/·/·/·/·/1/·/· | ·/·/2/·/· | · | 1/·/1/·/·/· | 3/·/·/·/·/·/·/· | · | hand-read (top hits): 5 (0/0/4/1) |  |
| `helpdesk` | Medium | 9.4 | ·/1/·/4/3/·/3/2/·/2 | ·/2/3/·/· | 7/·/4/·/· | ·/·/·/2/·/· | · | · | hand-read: 12 (0/3/7/2) | P-95, P-207 |
| `helpdesk_account` | Low | 1.1 | ·/3/·/·/·/·/·/·/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `helpdesk_fsm` | Low | 0.5 | ·/·/·/·/·/·/·/2/·/· | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `helpdesk_fsm_report` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `helpdesk_fsm_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `helpdesk_holidays` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `helpdesk_mail_plugin` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `helpdesk_repair` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `helpdesk_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `helpdesk_sale_loyalty` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `helpdesk_sale_timesheet` | Low | 4.2 | 1/·/·/1/·/·/1/2/·/· | · | 2/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-208 |
| `helpdesk_sms` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `helpdesk_stock` | Medium | 10.4 | 3/3/·/·/·/·/·/·/·/· | ·/·/·/1/· | · | · | · | · | hand-read: 4 (0/3/0/1) | P-61 |
| `helpdesk_stock_account` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `helpdesk_timesheet` | Low | 1.4 | ·/·/·/1/·/·/1/·/·/· | · | 1/·/1/·/· | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `hr_appraisal` | Low | 7.4 | ·/·/·/·/·/·/7/17/·/1 | ·/·/1/2/· | 9/·/4/·/· | · | ·/·/·/1/·/·/·/· | · | hand-read (top hits): 7 (0/0/7/0) |  |
| `hr_appraisal_skills` | Low | 3.9 | ·/·/·/·/·/·/4/1/·/· | ·/1/3/·/· | 4/·/1/·/· | · | · | · | hand-read (top hits): 4 (0/0/2/2) |  |
| `hr_appraisal_survey` | Low | 1.6 | ·/·/·/·/·/·/3/2/·/· | ·/·/·/1/· | 2/·/·/·/· | 2/·/·/·/·/· | · | · | hand-read (top hits): 3 (0/0/2/1) |  |
| `hr_attendance_gantt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_contract_salary` | Medium | 23.5 | 1/·/·/·/3/·/·/6/6/· | ·/1/1/3/· | 2/·/·/·/· | 24/·/3/1/·/· | · | · | hand-read: 42 (0/5/34/3) | P-64 |
| `hr_contract_salary_holidays` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `hr_contract_salary_payroll` | Low | 1.5 | ·/·/·/·/1/·/·/·/·/· | · | · | 3/·/·/1/·/· | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `hr_expense_extract` | Low | 1.1 | ·/·/·/1/·/·/1/·/·/· | · | · | 1/·/·/·/·/1 | · | · | hand-read (top hits): 2 (0/2/0/0) | P-39, P-214 |
| `hr_expense_predict_product` | Low | 0.1 | · | · | · | · | · | · | scanner-only |  |
| `hr_expense_stripe` | Low | 5.9 | 1/·/·/1/·/·/1/14/·/1 | · | · | 6/·/·/1/2/· | · | · | hand-read (top hits): 10 (0/0/5/5) |  |
| `hr_expense_stripe_demo` | Clean | 0.0 | ·/·/·/·/·/·/·/5/·/· | · | · | · | · | · | scanner-only |  |
| `hr_gantt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_holidays_gantt` | Clean | 0.0 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | scanner-only |  |
| `hr_mobile` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_payroll` | High | 28.8 | 2/1/·/1/9/·/11/5/·/3 | ·/2/2/10/· | 15/2/9/·/· | 1/·/1/2/·/· | ·/·/·/·/1/1/·/· | · | hand-read: 38 (2/9/23/4) | P-55, P-102, P-217, P-218, P-219, P-220, P-221 |
| `hr_payroll_account` | Low | 1.8 | ·/·/·/1/·/·/5/·/·/2 | 1/·/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `hr_payroll_account_iso20022` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_payroll_attendance` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_payroll_expense` | Low | 0.1 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `hr_payroll_fleet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_payroll_holidays` | Low | 0.5 | ·/·/·/2/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `hr_payroll_planning` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_payroll_sale_commission` | Low | 0.3 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `hr_recruitment_ai` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_recruitment_extract` | Low | 3.8 | 1/·/·/1/·/·/1/·/·/1 | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/1/1/0) |  |
| `hr_recruitment_integration_base` | Low | 1.6 | ·/·/·/·/·/·/2/2/·/· | ·/·/·/4/· | 1/·/·/·/· | · | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `hr_recruitment_integration_monster` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_recruitment_integration_skills_monster` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_recruitment_integration_website` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_recruitment_integration_website_monster` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_recruitment_reports` | Low | 0.6 | · | ·/1/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `hr_recruitment_sign` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `hr_referral` | Medium | 8.8 | 2/·/·/·/·/·/1/3/·/3 | ·/2/2/2/· | · | · | · | · | hand-read: 6 (0/1/3/2) | P-224 |
| `hr_sign` | Low | 6.8 | 2/·/·/·/·/·/1/1/·/1 | · | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `hr_work_entry_attendance` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `hr_work_entry_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_work_entry_holidays_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `hr_work_entry_planning` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `hr_work_entry_planning_attendance` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `iap_extract` | Low | 1.4 | ·/·/·/·/·/·/·/·/·/1 | · | · | ·/·/·/1/2/· | · | · | hand-read (top hits): 3 (0/1/2/0) | P-105 |
| `industry_fsm` | Low | 0.6 | ·/·/·/·/·/·/1/1/·/· | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `industry_fsm_repair` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `industry_fsm_report` | Low | 3.9 | 1/·/·/1/·/·/·/4/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-228 |
| `industry_fsm_sale` | Low | 3.0 | ·/·/·/·/1/·/3/12/·/· | · | · | 3/·/·/·/·/· | ·/·/·/·/1/1/·/· | · | hand-read (top hits): 4 (0/0/1/3) |  |
| `industry_fsm_sale_report` | Low | 0.4 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | scanner-only |  |
| `industry_fsm_sale_subscription` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `industry_fsm_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `industry_fsm_stock` | Low | 1.4 | ·/·/·/1/·/·/5/4/·/· | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `iot` | Medium | 12.8 | 2/·/·/·/·/·/4/1/·/1 | · | · | 5/·/1/·/·/5 | 2/·/·/·/2/·/·/· | · | hand-read: 13 (0/0/13/0) |  |
| `knowledge` | Low | 5.7 | ·/·/·/4/·/·/12/2/·/· | ·/·/1/2/· | 5/·/·/·/· | 1/·/·/·/·/· | ·/·/·/·/5/1/·/· | · | hand-read (top hits): 4 (0/0/3/1) |  |
| `l10n_ae_faf` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ae_hr_payroll` | Low | 1.1 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_ae_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ae_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ar_edi` | Low | 2.5 | ·/1/·/1/·/·/4/4/·/· | ·/·/1/·/· | 1/·/·/·/· | ·/·/·/·/3/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `l10n_ar_reports` | Low | 0.6 | · | ·/·/2/·/· | · | · | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `l10n_ar_reports_simple` | Low | 0.6 | ·/·/·/·/1/·/·/·/·/· | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `l10n_at_intrastat` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_at_pos` | Low | 0.8 | · | · | · | ·/·/·/·/3/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `l10n_at_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_at_saft` | Low | 0.6 | ·/·/·/1/·/·/·/·/·/· | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `l10n_au_aba` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_au_hr_payroll` | Low | 3.8 | ·/1/·/2/2/·/·/·/·/· | ·/·/·/1/· | 5/1/·/·/· | · | · | · | hand-read (top hits): 4 (0/1/2/1) | P-106 |
| `l10n_au_hr_payroll_account` | Medium | 13.7 | 2/3/·/4/5/·/2/4/·/· | ·/·/·/8/· | 1/·/1/·/· | · | · | · | hand-read: 16 (0/5/8/3) | P-229, P-230, P-231 |
| `l10n_au_hr_payroll_api` | Low | 3.3 | ·/·/·/·/3/·/5/2/·/· | ·/·/·/1/· | 1/·/1/·/· | ·/·/·/2/·/· | · | · | hand-read (top hits): 7 (0/2/5/0) | P-232 |
| `l10n_au_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bd_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bd_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bd_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_coda` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_coda_extension_number` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_codabox` | Low | 3.3 | ·/·/·/3/·/·/4/1/·/· | · | · | ·/·/·/2/3/· | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `l10n_be_codaclean` | Low | 1.8 | ·/·/·/·/2/·/2/·/·/· | · | · | ·/·/·/1/2/· | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `l10n_be_fiscal_categories` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_fiscal_categories_fleet` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_contract_salary` | Low | 7.6 | 2/·/·/·/·/·/·/2/·/· | · | 2/·/·/·/· | 4/·/·/·/·/· | · | · | hand-read (top hits): 6 (0/2/4/0) | P-233 |
| `l10n_be_hr_payroll` | High | 29.1 | ·/11/·/7/6/·/74/2/·/1 | ·/·/1/26/· | 3/·/2/·/· | ·/·/·/1/·/· | · | · | hand-read: 36 (0/0/19/17) |  |
| `l10n_be_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_acerta` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_attendance` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_dimona` | Low | 0.6 | · | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_be_hr_payroll_dimona_auto` | Medium | 16.8 | 5/·/·/3/·/·/6/·/·/· | · | 1/·/·/·/· | · | · | · | hand-read: 5 (0/5/0/0) | P-234 |
| `l10n_be_hr_payroll_fix` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_fleet` | Medium | 10.9 | 3/·/·/·/·/·/·/2/·/· | ·/·/·/1/· | 5/·/·/·/· | · | · | · | hand-read: 4 (0/1/2/1) | P-235 |
| `l10n_be_hr_payroll_group_s` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_partena` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_prisma` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_sd_worx` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_hr_payroll_ucm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_intervat` | Low | 4.8 | · | · | · | ·/·/·/1/1/· | · | 1 | hand-read (top hits): 3 (1/0/2/0) | P-35 |
| `l10n_be_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_pos_blackbox` | Low | 1.0 | ·/·/·/3/·/·/·/2/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_be_pos_blackbox_hr` | Low | 0.2 | ·/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-236 |
| `l10n_be_pos_blackbox_hr_pos_blackbox_be` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_pos_blackbox_loyalty` | Low | 0.4 | ·/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-107 |
| `l10n_be_pos_blackbox_pos_blackbox_be` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_pos_blackbox_self_order` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `l10n_be_pos_blackbox_settle_due` | Low | 0.6 | ·/·/·/1/1/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_be_pos_blackbox_urban_piper` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_reports` | Low | 7.0 | 1/·/·/1/·/·/·/·/·/1 | ·/·/·/1/· | 16/·/·/·/· | · | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `l10n_be_reports_client_nihil` | Low | 0.2 | ·/1/·/·/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_be_reports_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_reports_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_reports_vat_comment` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_saft` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_be_soda` | Low | 4.6 | 1/·/·/2/1/·/3/·/·/· | ·/·/2/·/· | · | · | · | · | hand-read (top hits): 4 (0/0/2/2) |  |
| `l10n_bf_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bg_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bg_reports_ledger` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bg_saft` | Low | 1.8 | ·/·/·/·/7/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 7 (0/0/1/6) |  |
| `l10n_bh_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bj_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_bo_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_avatax` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_br_avatax_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_edi` | Low | 0.3 | ·/·/·/·/·/·/1/·/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_br_edi_fiscal_reform` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_edi_pos` | Low | 4.8 | 1/·/·/1/·/·/1/·/·/· | ·/·/·/1/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 3 (0/1/1/1) | P-237 |
| `l10n_br_edi_pos_fiscal_reform` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_edi_sale` | Low | 0.2 | ·/·/·/·/·/1/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_br_edi_sale_fiscal_reform` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_edi_stock` | Low | 0.2 | ·/·/·/·/·/1/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_br_edi_website_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_br_sale_subscription` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_br_website_sale_fiscal_reform` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ca_check_printing` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ca_payment_cpa005` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_ca_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cd_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cf_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cg_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ch_hr_payroll` | Medium | 17.6 | 1/·/·/13/1/·/39/1/·/· | ·/1/5/3/· | 17/·/·/·/· | · | · | · | hand-read: 10 (0/0/2/8) |  |
| `l10n_ch_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ch_hr_payroll_elm_transmission_5_3` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ch_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ci_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cl_edi` | Medium | 9.0 | 1/·/·/9/4/·/6/4/·/· | · | · | ·/·/·/1/5/· | · | · | hand-read: 11 (0/5/6/0) | P-109, P-110, P-238 |
| `l10n_cl_edi_exports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cl_edi_factoring` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cl_edi_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cl_edi_stock` | Low | 1.9 | ·/·/·/1/·/·/·/·/·/· | ·/·/·/1/· | · | ·/·/·/1/2/· | · | · | hand-read (top hits): 4 (0/3/1/0) | P-111 |
| `l10n_cl_edi_stock_reform` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `l10n_cl_edi_website_sale` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_cl_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cl_reports_f29` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cm_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cn_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_co_dian` | Low | 4.8 | ·/·/·/1/·/·/4/2/·/· | ·/·/1/·/· | 3/·/3/·/· | ·/·/·/1/4/· | · | · | hand-read (top hits): 9 (0/0/8/1) |  |
| `l10n_co_edi` | Low | 2.7 | ·/·/·/·/·/·/·/·/1/· | · | · | 4/·/·/·/·/· | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `l10n_co_edi_mandate` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_co_edi_pos` | Low | 5.1 | 1/·/·/·/·/·/1/·/·/· | · | 3/·/1/·/· | ·/·/·/·/2/· | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `l10n_co_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cy_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cz_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_cz_reports` | Low | 0.4 | · | · | 2/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_de_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_de_pos_cert` | Low | 0.7 | ·/·/·/·/2/·/·/·/·/· | · | 1/·/·/·/· | · | · | · | hand-read (top hits): 2 (0/0/2/0) | P-36 |
| `l10n_de_pos_res_cert` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_de_reports` | Low | 1.4 | ·/·/·/·/·/·/·/1/·/· | ·/4/·/·/· | 1/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `l10n_de_reports_elster` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008_account_followup` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008_industry_fsm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_din5008_sale_renting` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_dk_intrastat` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_dk_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_dk_saft_import` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_do_check_printing` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_do_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_dz_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ec_edi` | Low | 2.8 | ·/2/·/6/·/·/·/2/·/· | ·/·/·/1/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_ec_edi_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ec_edi_stock` | Low | 2.6 | ·/·/·/·/·/·/5/2/·/· | · | · | ·/·/·/1/1/1 | · | · | hand-read (top hits): 3 (0/3/0/0) | P-43 |
| `l10n_ec_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ec_reports_ats` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_ee_intrastat` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_ee_reports` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_eg_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_eg_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_eg_iot` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `l10n_eg_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_employment_hero` | Low | 1.1 | ·/·/·/·/2/·/·/·/·/· | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `l10n_es_intrastat` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_es_real_estates` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_es_reports` | Low | 2.9 | ·/·/·/1/4/·/5/·/·/· | 1/·/·/·/· | 3/·/·/·/· | · | · | · | hand-read (top hits): 5 (0/0/0/5) |  |
| `l10n_es_reports_2024` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_es_reports_2025` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_es_reports_pos` | Low | 1.8 | ·/·/·/1/·/·/·/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `l10n_es_sale_amazon` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_et_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_eu_iot_scale_cert` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `l10n_eu_oss_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fi_edi` | Low | 0.9 | ·/·/·/1/·/1/4/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `l10n_fi_intrastat` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_fi_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fr_fec_import` | Low | 0.5 | ·/·/·/1/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `l10n_fr_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fr_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_fr_intrastat` | Low | 0.2 | ·/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_fr_reports` | Low | 2.7 | ·/·/·/2/·/·/·/·/·/· | ·/·/·/2/· | 1/·/1/·/· | ·/·/·/1/1/· | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `l10n_ga_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gn_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gq_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gr_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gt_edi` | Low | 1.4 | ·/·/·/·/·/·/·/4/·/· | ·/·/1/·/· | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_gt_edi_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_gw_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hk_hr_payroll` | Medium | 10.2 | 2/·/·/3/2/·/2/2/·/· | ·/·/·/3/· | 4/·/·/·/· | ·/·/·/2/·/· | · | · | hand-read: 9 (1/2/5/1) | P-114, P-115 |
| `l10n_hk_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hk_hr_payroll_empf` | Low | 2.9 | ·/·/·/1/·/·/1/·/·/1 | ·/·/5/·/· | 2/·/·/·/· | · | · | · | hand-read (top hits): 5 (0/0/5/0) |  |
| `l10n_hk_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hr_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hr_kuna_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hr_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_hu_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_id_hr_payroll` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_id_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_id_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ie_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ie_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_il_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_in_asset` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_in_edi_gstr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_in_hr_payroll` | Medium | 10.2 | ·/5/·/1/2/·/16/·/·/· | ·/·/·/5/· | 2/2/·/·/· | · | · | · | hand-read: 9 (0/2/4/3) | P-240 |
| `l10n_in_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_in_pos_urban_piper` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_in_reports` | Medium | 10.6 | ·/·/·/10/3/·/11/·/·/· | · | · | ·/·/·/8/2/· | ·/·/·/·/1/·/·/· | · | hand-read: 13 (0/2/11/0) | P-241 |
| `l10n_in_reports_gstr_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_it_hr_payroll_sd_worx` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_it_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_it_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_it_reports` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_it_riba` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_jo_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_jo_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_jo_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_jp_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_jp_zengin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ke_edi_oscu` | Low | 6.8 | ·/·/·/4/1/·/8/3/·/1 | ·/·/·/·/1 | · | ·/·/·/4/1/· | · | · | hand-read (top hits): 7 (0/2/4/1) | P-245 |
| `l10n_ke_edi_oscu_mrp` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ke_edi_oscu_pos` | Low | 0.5 | ·/·/·/·/1/·/·/·/·/· | · | · | ·/·/·/·/1/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_ke_edi_oscu_stock` | Medium | 13.1 | 2/·/1/8/·/·/3/3/·/· | ·/·/·/2/· | 1/·/·/·/· | ·/·/·/2/3/· | · | · | hand-read: 10 (0/3/7/0) | P-117, P-118 |
| `l10n_ke_hr_payroll` | Low | 7.5 | ·/2/·/1/·/·/13/1/·/· | ·/·/·/2/· | · | · | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `l10n_ke_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ke_reports` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_kh_reports` | Low | 0.2 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_km_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_kr_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_kz_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_latam_invoice_document_inter_company_rules` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lk_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lt_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lt_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lt_intrastat` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_lt_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lt_saft` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lt_saft_import` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lu_hr_payroll` | Low | 5.8 | ·/1/·/1/·/·/·/·/·/· | ·/·/·/1/· | 14/·/·/·/2 | · | · | · | hand-read (top hits): 3 (0/0/0/3) |  |
| `l10n_lu_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_lu_reports` | Low | 0.8 | ·/·/·/1/·/1/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_lv_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_lv_tax_report` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ma_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ma_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ma_reports` | Low | 0.2 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_ml_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mn_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mr_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mt_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mu_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mx_edi` | Medium | 15.2 | 2/·/·/·/2/·/2/2/·/· | ·/·/1/2/· | 7/·/4/·/· | ·/·/·/·/15/· | · | · | hand-read: 26 (0/1/24/1) | P-248 |
| `l10n_mx_edi_extended` | Low | 1.2 | ·/·/·/·/·/·/·/5/·/· | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `l10n_mx_edi_landing` | Low | 0.1 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_mx_edi_pos` | Low | 2.7 | ·/·/·/2/·/·/·/·/·/· | · | 3/·/3/·/· | · | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `l10n_mx_edi_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mx_edi_stock` | Low | 5.1 | 1/·/·/·/·/·/·/·/·/· | · | 3/·/3/·/· | · | · | · | hand-read (top hits): 4 (0/1/3/0) | P-249 |
| `l10n_mx_edi_website_sale` | Low | 2.4 | ·/·/·/·/·/·/·/·/1/1 | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_mx_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mx_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mx_hr_payroll_account_edi` | Low | 5.4 | 1/·/·/·/·/·/·/·/·/· | ·/·/1/·/· | 3/·/3/·/· | · | · | · | hand-read (top hits): 5 (0/1/4/0) | P-250 |
| `l10n_mx_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mx_reports_closing` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mx_xml_polizas` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_my_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_my_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_my_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_mz_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ne_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ng_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_nl_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_nl_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_nl_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_nl_reports` | Low | 0.9 | ·/·/·/1/·/·/1/1/·/· | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_nl_returns` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_no_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_no_saft` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_nz_eft` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_nz_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_om_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pe_edi` | Low | 3.4 | 1/·/·/1/·/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_pe_edi_pos` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_pe_edi_stock` | Low | 0.6 | ·/·/·/1/·/·/3/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_pe_reports` | Low | 1.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pe_reports_lib` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pe_reports_stock` | Low | 0.2 | ·/·/·/·/1/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-119 |
| `l10n_pe_reports_stock_landed_costs` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ph_check_printing` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ph_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pk_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pk_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pk_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_reports_account_saft` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_reports_jpk_fa` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_reports_pos_jpk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pl_reports_vat_eu` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pt_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_pt_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_reports_d300` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_saft` | Low | 0.3 | · | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_ro_saft_import` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ro_saft_stock` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `l10n_rs_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_rw_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sa_hr_payroll` | Low | 1.0 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_sa_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sa_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_se_bban` | Low | 0.2 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_se_pos` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_se_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_se_returns` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_se_sie4_export` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_se_sie4_import` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_se_sie_import` | Low | 0.2 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-253 |
| `l10n_sg_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_si_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_si_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_si_reports_ddv` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sk_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sk_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sk_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_sn_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_syscohada_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_td_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_test_website_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tg_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_th_reports` | Low | 1.1 | ·/·/·/·/·/·/11/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_tn_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tr_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tr_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tr_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tw_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_tz_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_ug_reports` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `l10n_uk_bacs` | Low | 4.0 | 1/·/·/·/·/·/·/·/·/· | ·/·/·/3/· | · | · | · | · | hand-read (top hits): 4 (0/0/4/0) |  |
| `l10n_uk_hmrc` | Low | 1.2 | · | · | · | ·/·/·/2/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_uk_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_uk_reports` | Low | 7.5 | ·/·/·/1/·/·/2/2/·/· | ·/·/1/1/· | · | ·/·/·/·/2/· | · | 3 | hand-read (top hits): 7 (3/0/4/0) | P-34 |
| `l10n_uk_reports_cis` | Low | 1.5 | · | · | 1/·/·/·/· | ·/·/·/2/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `l10n_us_1099` | Low | 0.6 | ·/1/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (1/0/0/0) | P-255 |
| `l10n_us_check_printing` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_us_direct_deposit` | Low | 0.8 | · | · | · | ·/·/·/·/3/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `l10n_us_hr_payroll` | Medium | 9.5 | 3/·/·/·/·/·/·/2/·/· | · | 1/·/·/·/· | · | · | · | hand-read: 3 (0/0/3/0) |  |
| `l10n_us_hr_payroll_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_us_hr_payroll_adp` | Low | 3.4 | 1/·/·/·/·/·/·/·/·/· | ·/1/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `l10n_us_payment_nacha` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_us_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_uy_edi` | Low | 5.7 | ·/·/1/2/·/·/3/·/·/1 | · | · | ·/·/·/2/1/· | · | · | hand-read (top hits): 5 (0/1/4/0) | P-256 |
| `l10n_uy_edi_stock` | Low | 0.3 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `l10n_uy_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_uz_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_vn_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_za_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `l10n_zm_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mail_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mail_mobile` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `maintenance_worksheet` | Low | 3.5 | 1/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `marketing_automation` | Low | 6.0 | ·/·/·/9/3/·/13/3/·/· | ·/·/1/1/· | 1/·/·/·/· | ·/·/·/·/3/· | · | · | hand-read (top hits): 8 (0/1/7/0) | P-260 |
| `marketing_automation_crm` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `marketing_automation_sms` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `marketing_automation_website_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `marketing_automation_whatsapp` | Clean | 0.0 | ·/·/·/·/·/·/·/3/·/· | · | · | · | · | · | sampled (special) |  |
| `mass_mailing_sale_subscription` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_account_enterprise` | Low | 0.3 | · | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `mrp_accountant` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_maintenance` | Low | 0.3 | ·/·/·/·/1/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `mrp_mps` | Low | 5.5 | ·/·/·/3/·/·/2/·/·/1 | ·/·/2/8/· | 3/·/·/·/· | ·/·/·/1/·/· | · | · | hand-read (top hits): 11 (0/0/11/0) |  |
| `mrp_plm` | Medium | 24.9 | 4/·/·/9/12/·/18/2/·/· | ·/·/1/·/· | 8/2/3/·/· | · | · | · | hand-read: 22 (0/3/19/0) | P-262 |
| `mrp_subcontracting_account_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_subcontracting_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_subcontracting_quality` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_workorder` | Low | 5.0 | ·/·/·/1/·/1/5/·/·/· | · | 1/·/·/·/1 | · | ·/·/·/1/4/·/·/· | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `mrp_workorder_expiry` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_workorder_hr_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_workorder_iot` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `mrp_workorder_plm` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `partner_commission` | Low | 6.2 | 1/·/·/1/·/·/1/3/·/1 | ·/·/·/2/· | 1/·/·/·/· | ·/·/·/2/·/· | · | · | hand-read (top hits): 6 (0/2/4/0) | P-129 |
| `payment_sepa_direct_debit` | Low | 3.5 | ·/·/1/1/·/·/·/·/·/· | · | · | ·/·/·/2/·/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `planning` | Medium | 20.9 | 2/2/1/4/7/·/8/4/·/1 | ·/1/·/16/· | 3/·/·/·/· | 1/·/·/2/·/· | ·/·/·/·/1/·/·/· | · | hand-read: 30 (0/7/22/1) | P-60, P-131, P-132 |
| `planning_attendance` | Low | 0.3 | · | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `planning_holidays` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `planning_hr_skills` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_account_reports` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_appointment` | Low | 0.2 | · | · | · | · | ·/·/·/·/·/1/·/· | · | scanner-only |  |
| `pos_avatax` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_barcodelookup` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_blackbox_be` | Medium | 10.3 | 1/·/·/5/·/1/13/14/·/1 | · | 1/·/·/·/· | 1/·/·/·/·/2 | ·/·/1/·/·/·/·/· | · | hand-read: 5 (0/1/3/1) | P-264 |
| `pos_enterprise` | Medium | 11.4 | 2/·/·/1/5/·/3/·/1/2 | · | · | 1/·/·/1/·/· | 1/·/·/·/·/·/·/· | · | hand-read: 10 (3/2/4/1) | P-74, P-133, P-265 |
| `pos_enterprise_sms_whatsapp` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_event_iot` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_hr_mobile` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_iot` | Low | 6.6 | 2/·/·/·/·/·/·/·/·/· | · | · | · | 1/·/·/·/1/·/·/· | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `pos_iot_adam_scale` | Low | 1.0 | · | · | · | ·/·/·/·/·/2 | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `pos_iot_ingenico` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_iot_six` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_iot_worldline` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_mobile` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_online_payment_self_order_preparation_display` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | sampled (random) |  |
| `pos_order_tracking_display` | Low | 0.7 | · | · | · | · | 1/1/·/·/·/·/·/· | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `pos_platform_order` | Low | 1.0 | ·/·/·/·/3/·/·/·/·/· | · | · | · | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 3 (1/0/0/2) | P-135 |
| `pos_platform_order_gofood` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_platform_order_grabfood` | Low | 0.3 | ·/·/·/·/·/·/1/·/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_pricer` | Low | 1.4 | ·/·/·/·/2/·/2/·/·/1 | · | · | · | ·/·/·/·/2/·/·/· | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `pos_restaurant_appointment` | Low | 0.9 | ·/·/·/·/·/·/5/5/·/· | · | · | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_restaurant_preparation_display` | Low | 1.6 | ·/·/·/3/·/2/1/·/·/· | · | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `pos_restaurant_urban_piper` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_sale_purchase_stock_inter_company_rules` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_sale_stock_renting` | Low | 0.2 | ·/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_sale_subscription` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | sampled (random) |  |
| `pos_self_order_iot` | Low | 0.6 | · | · | 1/·/·/·/· | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/0/2) |  |
| `pos_self_order_preparation_display` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `pos_settle_due` | Low | 1.1 | ·/·/·/·/·/·/·/·/·/1 | · | 1/·/1/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `pos_tyro` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `pos_urban_piper` | High | 26.8 | 5/·/·/4/6/·/6/23/·/1 | 1/·/·/·/· | · | 10/·/14/·/·/· | 1/1/·/·/·/·/·/· | · | hand-read: 37 (1/4/18/14) | P-136, P-137, P-271 |
| `pos_urban_piper_enhancements` | Low | 0.8 | · | ·/·/·/1/· | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 2 (0/2/0/0) | P-138 |
| `pos_urban_piper_ubereats` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `product_barcodelookup` | Low | 1.7 | ·/·/·/3/·/·/1/1/·/· | · | · | ·/·/·/1/1/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `product_unspsc` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_account_asset` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_account_budget` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_enterprise` | Low | 1.2 | ·/·/·/·/·/·/3/1/·/· | ·/·/·/1/· | · | · | ·/·/·/·/·/2/·/· | · | hand-read (top hits): 1 (0/1/0/0) | P-272 |
| `project_enterprise_hr` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_enterprise_hr_skills` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_forecast` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `project_helpdesk` | Clean | 0.0 | ·/·/·/·/·/·/·/4/·/· | · | · | · | · | · | scanner-only |  |
| `project_holidays` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_hr_payroll_account` | Low | 0.1 | · | · | · | · | · | · | scanner-only |  |
| `project_mrp_workorder_account` | Clean | 0.0 | ·/·/·/·/·/·/·/2/·/· | · | · | · | · | · | scanner-only |  |
| `project_sale_subscription` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `project_timesheet_forecast` | Low | 3.4 | 1/·/·/·/·/·/·/1/·/· | ·/·/1/·/· | · | · | · | · | hand-read (top hits): 2 (1/0/0/1) | P-139 |
| `project_timesheet_forecast_sale` | Low | 0.1 | · | · | · | · | · | · | scanner-only |  |
| `purchase_accountant` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) | P-311 |
| `purchase_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `purchase_mrp_workorder_quality` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `quality` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) | P-312 |
| `quality_control` | Medium | 8.1 | 2/·/·/5/2/·/1/6/·/· | · | 1/·/·/·/· | · | · | · | hand-read: 4 (0/4/0/0) | P-140, P-275 |
| `quality_control_iot` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `quality_control_picking_batch` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `quality_control_worksheet` | Low | 3.5 | 1/·/·/1/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-276 |
| `quality_iot` | Low | 0.5 | · | · | · | ·/·/·/·/·/1 | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `quality_mrp` | Low | 0.8 | ·/·/·/·/3/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 3 (0/3/0/0) | P-277 |
| `quality_mrp_workorder` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `quality_mrp_workorder_iot` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `quality_mrp_workorder_worksheet` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `quality_repair` | Low | 0.9 | ·/·/·/1/2/·/2/2/·/· | · | · | · | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `room` | Low | 2.6 | ·/·/·/·/·/·/·/·/·/1 | ·/·/2/2/· | · | 2/1/·/·/·/· | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 7 (0/0/6/1) |  |
| `sale_account_accountant` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `sale_amazon` | Low | 4.8 | ·/·/·/4/1/1/5/·/·/3 | · | 1/·/·/·/· | ·/·/·/3/1/· | · | · | hand-read (top hits): 6 (0/0/6/0) | P-41 |
| `sale_amazon_avatax` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_commission` | Low | 2.7 | ·/·/·/·/5/·/2/3/·/1 | ·/·/·/1/· | 1/·/·/·/· | · | · | · | hand-read (top hits): 6 (0/0/1/5) |  |
| `sale_commission_margin` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_commission_subscription` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_external_tax` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `sale_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_lazada` | Low | 3.2 | ·/·/·/2/·/·/4/·/·/· | ·/·/·/2/· | 1/·/·/·/· | ·/·/·/2/2/· | · | · | hand-read (top hits): 6 (0/1/4/1) | P-278 |
| `sale_management_renting` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_mrp_renting` | Low | 0.1 | · | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_planning` | Low | 4.3 | ·/·/·/·/1/·/1/·/·/· | ·/·/·/7/· | 1/·/1/·/1 | · | · | · | hand-read (top hits): 10 (0/2/7/1) | P-279 |
| `sale_project_forecast` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_purchase_inter_company_rules` | Low | 0.2 | ·/·/·/·/·/·/2/4/·/· | · | · | · | · | · | scanner-only |  |
| `sale_purchase_stock_inter_company_rules` | Low | 0.3 | ·/·/·/1/·/·/·/2/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_renting` | Low | 1.6 | · | ·/1/1/·/· | 5/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `sale_renting_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_renting_intrastat` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_renting_planning` | Low | 0.6 | ·/·/·/·/1/·/3/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sale_renting_project` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sale_shopee` | Medium | 8.0 | 1/·/·/3/·/·/5/·/·/2 | · | · | ·/·/·/3/3/· | · | 1 | hand-read: 8 (1/0/7/0) | P-41 |
| `sale_stock_renting` | Medium | 8.9 | 2/·/·/1/5/·/5/·/·/1 | ·/·/·/1/· | · | · | · | · | hand-read: 8 (0/2/5/1) | P-141 |
| `sale_subscription` | Medium | 11.2 | ·/·/·/1/7/·/9/7/1/1 | 1/·/·/1/· | 5/·/·/·/· | 2/·/·/3/2/· | · | · | hand-read: 17 (2/2/11/2) | P-75, P-142, P-143 |
| `sale_subscription_external_tax` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `sale_subscription_partnership` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `sale_subscription_stock` | Low | 0.1 | ·/·/·/·/·/·/1/4/·/· | · | · | · | · | · | scanner-only |  |
| `sale_subscription_timesheet` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | scanner-only |  |
| `sale_tiktok` | Low | 3.0 | ·/·/·/·/·/·/1/·/·/2 | ·/·/·/2/· | · | 1/·/·/2/2/· | · | · | hand-read (top hits): 7 (0/0/5/2) |  |
| `sale_timesheet_enterprise` | Low | 1.1 | ·/1/·/·/·/·/·/2/·/1 | ·/1/1/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `sale_timesheet_enterprise_holidays` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `sign` | Medium | 12.7 | ·/·/·/1/5/·/16/16/·/2 | ·/1/1/2/· | 8/·/5/·/· | 5/1/·/·/·/· | ·/·/1/·/1/2/·/· | · | hand-read: 20 (0/2/14/4) | P-26, P-282 |
| `sign_ai` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `sign_emsigner` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `sign_itsme` | Low | 0.2 | · | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `snailmail_account_followup` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `social` | Medium | 15.0 | 2/·/·/·/·/·/5/2/2/1 | ·/·/1/2/· | 1/·/1/·/· | 1/·/·/1/1/· | ·/·/·/·/3/1/·/· | · | hand-read: 11 (0/2/6/3) | P-284, P-285 |
| `social_crm` | Low | 0.2 | ·/1/·/·/·/·/·/1/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `social_demo` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `social_facebook` | Low | 5.1 | ·/·/·/1/·/·/6/8/·/· | · | · | 4/·/·/·/·/· | · | 2 | hand-read (top hits): 6 (0/2/4/0) | P-31, P-32 |
| `social_instagram` | Low | 8.0 | ·/·/·/1/·/·/5/8/·/· | · | · | 2/·/·/1/·/· | · | 2 | hand-read (top hits): 5 (0/2/3/0) | P-31, P-32 |
| `social_linkedin` | Low | 1.7 | ·/·/·/2/·/·/6/5/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) | P-32 |
| `social_push_notifications` | Low | 4.8 | 1/·/·/2/·/·/3/·/·/1 | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 2 (0/1/1/0) | P-286 |
| `social_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `social_test_full` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `social_twitter` | Low | 2.5 | ·/·/·/1/·/·/7/8/·/· | · | · | 2/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `social_youtube` | Low | 3.7 | ·/·/·/·/·/·/5/10/·/· | · | · | 1/·/·/·/·/· | 1/·/·/·/·/·/·/· | 2 | hand-read (top hits): 3 (0/2/1/0) | P-31, P-287 |
| `spreadsheet_dashboard_account_accountant` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_documents` | Low | 0.5 | · | ·/·/·/1/· | 1/·/·/·/· | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `spreadsheet_dashboard_edition` | Low | 0.1 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_helpdesk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_hr_payroll` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_hr_referral` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_marketing_automation` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_mrp_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_purchase_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_sale_renting` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_sale_subscription` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_dashboard_stock` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `spreadsheet_edition` | Low | 1.5 | ·/·/·/2/2/·/2/3/·/· | · | · | · | ·/·/·/·/1/·/·/· | · | hand-read (top hits): 2 (0/1/1/0) | P-289 |
| `spreadsheet_sale_management` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `stock_accountant` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `stock_barcode` | Medium | 10.7 | 2/·/·/·/·/·/8/·/·/4 | · | · | 6/·/·/·/·/· | 2/·/·/·/3/·/·/· | · | hand-read: 8 (0/1/7/0) | P-290 |
| `stock_barcode_barcodelookup` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `stock_barcode_mrp` | Low | 5.1 | 1/·/·/·/·/·/4/·/·/2 | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-291 |
| `stock_barcode_mrp_subcontracting` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `stock_barcode_picking_batch` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `stock_barcode_product_expiry` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `stock_barcode_quality_control` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `stock_barcode_quality_control_picking_batch` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `stock_barcode_quality_mrp` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `stock_enterprise` | Low | 0.2 | · | ·/1/·/·/· | · | · | · | · | hand-read (top hits): 1 (0/0/0/1) |  |
| `stock_fleet_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `stock_intrastat` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `test_ai_fields` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_appointment_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_data_cleaning` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_discuss_full_enterprise` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_documents_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_event_full_enterprise` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_l10n_be_hr_payroll_account` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_l10n_hk_hr_payroll_account` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_l10n_us_hr_payroll_account` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_mail_enterprise` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_marketing_automation` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_sale_subscription` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_sign` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_spreadsheet_edition` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_timer` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_web_cohort` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_web_gantt` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_web_studio` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_website_sale_full` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `test_whatsapp` | Not scanned (test module) | · | · | · | · | · | · | · | · | |
| `timer` | Low | 1.5 | · | ·/·/·/1/· | · | · | 1/·/·/·/·/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `timesheet_grid` | Medium | 17.9 | 1/·/4/·/1/·/2/7/·/· | ·/·/·/2/· | · | ·/·/·/7/·/· | 1/1/·/·/1/·/·/· | · | hand-read: 16 (0/4/10/2) | P-149, P-150 |
| `timesheet_grid_holidays` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `voip` | Low | 1.4 | ·/·/·/1/·/·/·/·/·/· | · | 1/·/·/·/· | · | 2/1/·/·/·/·/·/· | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `voip_ai` | Low | 1.1 | · | · | · | ·/·/·/1/1/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `voip_crm` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) | P-313 |
| `voip_helpdesk` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `voip_hr` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) | P-314 |
| `voip_hr_recruitment` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `voip_onsip` | Clean | 0.0 | · | · | · | · | · | · | sampled (random) |  |
| `voip_sale_subscription` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `voip_sms` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `web_cohort` | Low | 3.5 | ·/·/·/2/·/·/6/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-295 |
| `web_enterprise` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `web_gantt` | Low | 0.1 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | scanner-only |  |
| `web_grid` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `web_map` | Low | 0.1 | ·/·/·/·/·/·/1/1/·/· | · | · | · | · | · | scanner-only |  |
| `web_mobile` | Low | 0.2 | · | · | · | · | 1/·/·/·/·/·/·/· | · | scanner-only |  |
| `web_studio` | High | 35.5 | 5/10/·/5/11/·/9/11/·/3 | ·/·/·/8/2 | · | 18/1/·/·/·/· | ·/·/·/·/3/7/·/· | · | hand-read: 45 (0/1/41/3) | P-24, P-62, P-69, P-173 |
| `web_studio_ai_fields` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_appointment` | Low | 0.4 | ·/·/·/·/·/1/·/·/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `website_appointment_account_payment` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_appointment_crm` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_appointment_sale` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_appointment_sale_project` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_crm_iap_reveal_enterprise` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_delivery_sendcloud` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_documents` | Low | 0.2 | · | · | 1/·/·/·/· | · | · | · | scanner-only |  |
| `website_enterprise` | Low | 0.2 | · | · | · | · | ·/·/·/·/1/·/·/· | · | scanner-only |  |
| `website_event_social` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_event_track_gantt` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_event_track_social` | Low | 0.2 | ·/·/·/·/·/·/·/·/·/1 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `website_generator` | Low | 1.4 | ·/·/·/·/·/·/2/1/·/· | ·/·/·/1/· | · | ·/·/·/1/·/· | 2/·/·/·/·/·/·/· | · | hand-read (top hits): 2 (0/0/1/1) |  |
| `website_generator_sale` | Low | 0.2 | ·/·/·/·/·/·/2/·/·/· | · | · | · | · | · | scanner-only |  |
| `website_helpdesk` | Low | 0.9 | ·/·/·/·/·/·/2/2/·/· | · | · | 3/·/·/·/·/· | · | · | hand-read (top hits): 3 (0/0/2/1) |  |
| `website_helpdesk_forum` | Low | 4.3 | 1/·/·/·/·/1/1/4/·/· | · | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 3 (0/0/3/0) |  |
| `website_helpdesk_knowledge` | Low | 3.0 | 1/·/·/·/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `website_helpdesk_livechat` | Low | 0.8 | ·/·/·/1/·/·/·/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/1/0/0) | P-301 |
| `website_helpdesk_sale_loyalty` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_helpdesk_slides` | Low | 1.4 | ·/·/·/·/·/·/·/4/·/2 | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `website_helpdesk_slides_forum` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_knowledge` | Low | 1.0 | · | · | · | ·/2/·/·/·/· | · | · | hand-read (top hits): 2 (0/0/2/0) |  |
| `website_product_barcodelookup` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_sale_dashboard` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_sale_external_tax` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale_fedex` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `website_sale_renting` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale_renting_planning` | Clean | 0.0 | ·/·/·/·/·/·/·/1/·/· | · | · | · | · | · | sampled (special) |  |
| `website_sale_stock_renting` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_sale_subscription` | Clean | 0.0 | ·/·/·/·/·/·/·/3/·/· | · | · | · | · | · | sampled (special) |  |
| `website_sale_ups` | Clean | 0.0 | · | · | · | · | · | · | sampled (special) |  |
| `website_studio` | Low | 3.1 | ·/·/·/·/1/·/2/·/·/· | · | · | 3/3/·/·/·/· | ·/·/·/·/2/1/·/· | · | hand-read (top hits): 7 (0/1/6/0) | P-157 |
| `whatsapp` | Medium | 21.2 | 5/·/·/5/1/·/8/12/·/1 | ·/·/1/·/· | · | 3/·/3/·/1/· | · | · | hand-read: 14 (0/1/13/0) | P-67, P-309 |
| `whatsapp_account` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_account_followup` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_calendar` | Low | 0.2 | ·/·/·/·/·/·/1/·/·/· | · | · | · | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `whatsapp_delivery` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_event` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_hr_referral` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_identifiers` | Low | 0.1 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_oauth` | Low | 0.6 | · | · | · | ·/·/·/1/·/· | · | · | hand-read (top hits): 1 (0/0/1/0) |  |
| `whatsapp_payment` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_pos` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_sale` | Clean | 0.0 | · | · | · | · | · | · | scanner-only |  |
| `whatsapp_sign` | Low | 0.3 | ·/·/·/·/·/·/1/3/·/· | · | · | · | · | · | scanner-only |  |
| `whatsapp_stock` | Low | 0.1 | ·/·/·/·/·/·/1/2/·/· | · | · | · | · | · | scanner-only |  |
| `whatsapp_website_sale` | Low | 0.1 | ·/·/·/·/·/·/1/1/·/· | · | · | · | · | · | scanner-only |  |
| `worksheet` | Low | 5.3 | 1/·/·/1/1/·/4/·/·/· | ·/·/1/3/· | · | 1/·/·/·/·/· | · | · | hand-read (top hits): 7 (0/1/5/1) | P-310 |

### 12.4 Per-module findings

IDs P-49 to P-73 are last round's findings, unchanged: the second reading did not disprove any of them, so none is withdrawn (some were rated bounded by a reviewer on scale grounds; see 12.7). New IDs continue from P-74. Status: **confirmed** = I opened the whole function and the pattern is there. **likely** = a reviewer read the function; I re-opened the cited line only. Severity depends on whether the path is interactive, cron or admin-only, how many rows the table has, and whether the field is shown in a list/kanban view. Line numbers are those of the checked-out tree and will drift on upgrade. Rows are ordered by severity, then by the priority modules of the previous plan, then by module name.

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
| P-74 | High | `pos_enterprise` | `ee/pos_enterprise/models/pos_prep_display.py:131` | for each display it runs `self.env['pos.prep.order'].search([]) - open_pdis_lines...prep_order_id`, then a `pos.prep.state` search per done order (line 133) | one query per completed prep order for every display, plus an unbounded search of all prep orders, so cost grows with order volume | use one `_read_group` on pos.prep.state restricted to the done orders (or a bounded date window) instead of per-order searches. | confirmed |
| P-75 | High | `sale_subscription` | `ee/sale_subscription/models/sale_order.py:1232` | `self.search([('subscription_state','=','3_progress'),...])` has no limit, then each subscription runs `_get_subscription_delta` twice (a sale.order.log search each, line 2048) and a per-record `write` | 3 or more queries and a write for each running subscription in one cron transaction | fetch the logs in one `_read_group`/batch search and write in batches with commits. | confirmed |
| P-76 | Medium | `stock` | `ce/addons/stock/models/stock_move.py:1191` | `loc_dest._get_putaway_strategy(product, lot['quantity'])` for every generated lot | each generated lot or serial runs putaway searches, and the count can reach thousands | for a single product and destination, compute the putaway once for the count, or batch it. | likely |
| P-77 | Medium | `stock` | `ce/addons/stock/models/stock_move.py:1270` | per move, `stock.package.search_fetch(...)`, a `_get_push_rule` search and a `move_dest_ids` write | this runs on receipt validation, so it makes several queries per move for large receipts | prefetch packages and push rules per group. | likely |
| P-78 | Medium | `stock` | `ce/addons/stock/models/stock_orderpoint.py:237` | per orderpoint, `stock.rule._read_group([...])` | one rule aggregate per orderpoint across replenishment lists | compute the route map once per recordset. | likely |
| P-79 | Medium | `mrp` | `ce/addons/mrp/models/mrp_production.py:756` | per MO, `stock.move.search_count([...], limit=1)` plus a `stock.location._search` for child locations | queries on the big stock.move table run per MO in the list view when the reception-report group is enabled | batch the check per warehouse or picking type. | likely |
| P-80 | Medium | `sale` | `ce/addons/sale/models/sale_order.py:38` | `_order = 'date_order desc, id desc'` while `date_order` has no index | default list and search ordering on the largest transactional table needs a sort over all matching rows | add `index=True` to `date_order`. | likely |
| P-81 | Medium | `crm` | `ce/addons/crm/models/crm_team.py:431` | `duplicates_lead_cache[lead] = lead._get_lead_duplicates(email=lead.email_from)` runs for every pending lead of every team | the assignment cron runs one duplicate search per lead, so it scales with lead intake | batch the duplicate lookup by email or phone across all leads. | likely |
| P-82 | Medium | `website` | `ce/addons/website/models/website.py:1991` | cron calls `_is_snippet_used` per distinct snippet key, and each call runs a `UNION` of `regexp_matches` over every html column of every table | about 100 snippet keys times full-table regex scans over all html fields | scan each html column once for all `data-snippet` values, or run it less often and off-peak. | confirmed |
| P-83 | Medium | `website_sale` | `ce/addons/website_sale/models/website.py:922` | the cron searches all abandoned carts per website with no limit, then `template.send_mail(sale_order.id, ...)` runs per order in one transaction | an unbounded cron batch and a long transaction | add a limit with the `_commit_progress` pattern. | likely |
| P-84 | Medium | `account_accountant` | `ee/account_accountant/models/account_bank_statement.py:352` | `for st_line_id ... in cr.fetchall(): st_line.set_line_bank_statement_line(...)` | each call runs its own `account.move.line.search([('id','in',ids),('reconciled','=',False)])` and then reconciles, so there are several queries per statement line. The cron batch_size and limit_time bound it, but the manual and online-sync path (up to 80 lines inline) is not bounded the same way | pre-fetch the unreconciled move lines for all matched statement lines in one search and pass the records in. | likely |
| P-85 | Medium | `account_sepa_direct_debit` | `ee/account_sepa_direct_debit/models/sdd_mandate.py:367` | `self.search([('state','=','active')])` unbounded, then partitions and sends reminders in Python | active mandates scale with the customer base | batch the search by id or move the date logic into the domain. | likely |
| P-86 | Medium | `ai` | `ee/ai/models/ai_embedding.py:78` | `self.search([("embedding_vector","=",False),("has_embedding_generation_failed","=",False)])` has no limit, then slices `[:batch_size]` | a large backlog after a bulk import loads every missing embedding row on each cron run | pass `limit=batch_size` to the search and use a separate `search_count` for the remaining-work figure. | likely |
| P-87 | Medium | `data_cleaning` | `ee/data_cleaning/models/data_merge_model.py:272` | per group it calls `create`, `_elect_master_record`, `merge_records` and `unlink` | cron time grows with the number of duplicate groups on large tables | batch the group and record creation and the unlinks. | likely |
| P-88 | Medium | `data_cleaning` | `ee/data_cleaning/models/data_merge_record.py:509` | `cr.execute(q, params)` inside `for model in models_to_adapt: for rec_id in source_ids` with a savepoint each | statements scale as tables times source ids | use `record_id = ANY(%s)` to run one UPDATE per table. | confirmed |
| P-89 | Medium | `documents` | `ee/documents/controllers/documents.py:220` | `self._get_folder_children(folder_sudo)` per subfolder, recursively | one query per folder in the tree | do a single `child_of` search for the whole tree. | likely |
| P-90 | Medium | `documents` | `ee/documents/controllers/documents.py:362` | `{sub.id: ShareRoute._get_folder_children(sub) for sub in sub_documents_sudo ...}` runs one search per subfolder | N+1 queries on the public folder page, and the searches have no limit | fetch the children of all subfolders in one search with `folder_id in` and group them. | confirmed |
| P-91 | Medium | `documents_account` | `ee/documents_account/models/account_move.py:45` | per move `documents.document.sudo().search(["/",("attachment_id","=",prev),("previous_attachment_ids","in",prev)],limit=1)` | one search per move when attachments are written in bulk | do one search with `in` over all previous attachment ids. | likely |
| P-92 | Medium | `equity` | `ee/equity/models/res_partner.py:61` | `equity.valuation.search([('partner_id','=',partner.id)...])` per partner | N+1 queries on the partner list or kanban | use one read_group or one search with `partner_id in`. | likely |
| P-93 | Medium | `esg_csrd` | `ee/esg_csrd/controllers/main.py:44` | sudo `account.move.search` for all posted vendor bills in the period, with no limit, followed by `.reconciled_payment_ids` | this loads every vendor bill and its payments on a large database | aggregate in SQL or read_group. | likely |
| P-94 | Medium | `gamification` | `ce/addons/gamification/models/gamification_goal.py:218` | per goal, `Obj.search_count(domain)` or `Obj._read_group(...)` with the domain evaluated by `safe_eval`, followed by `goal.write(values)` | the cron's cost scales with users times definitions, with no batching beyond the commit per definition | group goals that share a definition and a domain, and write once per identical value set. | likely |
| P-95 | Medium | `helpdesk` | `ee/helpdesk/models/helpdesk_team.py:992` | `search([('stage_id.fold','=',False),('team_id','in',...)])` has no limit and no date filter. The cron then filters `write_date <= threshold` in Python and runs `ticket.write({'stage_id': ...})` per ticket | every open ticket of the auto-close teams is loaded, and the writes run one at a time on every cron run. | add the write_date threshold to the domain (per team), then write once per target stage. | likely |
| P-96 | Medium | `hr_attendance` | `ce/addons/hr_attendance/models/hr_attendance.py:610` | searches all open attendances (`check_out = False`) with no limit, then all closed attendances since the oldest open one (`('check_in','>',to_verify_min_date)`). It then loops per attendance calling `_get_version`, `_get_expected_attendances`, `write` and `message_post`. | one stale open attendance pulls in every employee's attendances back to its date, and the cron makes per-record calendar and ORM calls in one transaction. | bound the previous-attendance search to a recent window, batch the cron, and group the writes. | confirmed |
| P-97 | Medium | `hr_attendance` | `ce/addons/hr_attendance/models/hr_attendance.py:674` | searches every attendance touching yesterday (`check_in`/`check_out` ranges joined by OR) and every employee `('id','not in', checked_in_employees.ids)` with no limit, then builds a vals dict per absent employee. | the OR on unindexed `check_out` forces a seq scan, and the cron scales with total headcount and attendance volume. | use `_read_group` on employee_id with an indexed range, and process in batches. | likely |
| P-98 | Medium | `hr_gamification` | `ce/addons/hr_gamification/models/hr_employee.py:24` | runs `gamification.goal.search` and `gamification.badge.user.search` for each employee in non-stored computes. | a 80-record employee kanban or list issues about 160 queries. | read_group or one search with `in employees.ids`, then group in Python. | likely |
| P-99 | Medium | `hr_holidays` | `ce/addons/hr_holidays/models/hr_leave.py:442` | the constraint calls a helper that does `hr.version.sudo().search(domain)` for every leave. | bulk leave creation (generate-multi wizard, imports) issues one version search per leave. | search once for all employees and group in memory. | likely |
| P-100 | Medium | `hr_holidays` | `ce/addons/hr_holidays/models/hr_leave.py:1691` | the cron takes all active leaves starting in the next 31 days, then calls `leave_type.get_allocation_data(leave.employee_id, date)` for each. | that is a heavy per-leave computation, unbounded, in one transaction. | batch per employee and leave type, and cap the cron batch. | likely |
| P-101 | Medium | `hr_holidays` | `ce/addons/hr_holidays/models/hr_leave_allocation.py:684` | `self.search` of all validated accrual allocations has no limit. Its `nextcall` and `date_to` domain terms hit unindexed Date fields. | the whole company's allocations are processed in a single cron run. | index `nextcall`, and process in batches with `_trigger`. | likely |
| P-102 | Medium | `hr_payroll` | `ee/hr_payroll/models/hr_payslip.py:2025` | two unbounded `search()` calls cover the last 3 months and the last 3 years of payslips, followed by `_get_line_values` and a Python loop over `slip` x `cost_codes` | a large company with 36 months of payslips loads tens of thousands of payslips every time the dashboard opens. | use `_read_group` on `payslip_line` by month and year with a sum, or cache the result. | likely |
| P-103 | Medium | `hr_presence` | `ce/addons/hr_presence/models/hr_employee.py:50` | the cron loops all employees of the company. Each iteration runs `res.users.log.search(...)` and `mail.message.search_count(...)`, each filtered by that employee's user. | this is 1 or 2 queries per employee on the large mail.message and users.log tables, in a cron. | use one `_read_group` over the author_ids or user ids for the day. | confirmed |
| P-104 | Medium | `html_editor` | `ce/addons/html_editor/controllers/main.py:234` | per attachment, `Views.search([('arch_db','like','"%s"' % url), ...])`. | each id costs a full scan of the view arch column. | do one combined OR search, or bound the ids. | likely |
| P-105 | Medium | `iap_extract` | `ee/iap_extract/models/extract_mixin.py:106` | `search(self._get_validation_domain())` has no limit and is followed by a `record._contact_iap_extract('validate', ...)` call per record | a backlog means one long blocking cron holding a transaction, with a network call per record and no commit between them. | add a limit, commit per batch, and re-trigger the cron. | likely |
| P-106 | Medium | `l10n_au_hr_payroll` | `ee/l10n_au_hr_payroll/models/hr_payslip.py:246` | for each AU slip it calls `slip._l10n_au_get_year_to_date_slips(...)`, which runs `env["hr.payslip"].search([employee_id, company_id, state, date_from range])` (helper at line 405) | this non-stored compute does one search per payslip, so a batch or list of N slips costs N queries | fetch all year-to-date slips for the whole recordset in one grouped search and split them in Python. | likely |
| P-107 | Medium | `l10n_be_pos_blackbox_loyalty` | `ee/l10n_be_pos_blackbox_loyalty/models/product_template.py:17` | per product in the `@api.constrains('taxes_id')` loop it runs the same `pos.config.search([...be_comp...])` and `_get_program_ids()` per config | the search does not depend on the loop variable, so a bulk BE product import or tax change repeats it for every product | hoist the config and program lookup out of the product loop. | likely |
| P-108 | Medium | `l10n_br` | `ce/addons/l10n_br/controllers/portal.py:18` | `res.city.sudo().search([('country_id.code','=','BR')])` with no limit. | the portal address page loads and renders about 5.5k cities on every view. | load cities lazily by state or autocomplete. | likely |
| P-109 | Medium | `l10n_cl_edi` | `ee/l10n_cl_edi/models/account_move.py:1018` | unbounded search of accepted/claimed `out_invoice` moves with `l10n_cl_claim = False`, then `l10n_cl_verify_claim_status()` and `cr.commit()` per move | the set can grow with invoice history, with one network call per move in the cron | add a limit and a date window. | likely |
| P-110 | Medium | `l10n_cl_edi` | `ee/l10n_cl_edi/models/account_move.py:1052` | `for record in self.search([('l10n_cl_dte_status','=','not_sent')])` with no limit, then `l10n_cl_send_dte_to_sii()` and `cr.commit()` per move | a backlog during a SII outage turns the cron into a long run of network calls with no cap | add a limit and re-trigger the cron, as other crons here do. | likely |
| P-111 | Medium | `l10n_cl_edi_stock` | `ee/l10n_cl_edi_stock/models/account_move.py:21` | `Picking.search([('l10n_cl_dte_status','=','not_sent')])` and the `ask_for_status` equivalent with no limit, with a SII call and `cr.commit()` per picking | an unbounded backlog makes a long-running cron | add a limit and re-trigger the cron. | likely |
| P-112 | Medium | `l10n_fr_pdp` | `ce/addons/l10n_fr_pdp/models/account_move.py:78` | stored computes on account.move depend on `line_ids.matched_credit_ids.credit_move_id` and `line_ids.matched_debit_ids.debit_move_id`; the last-flow compute (line 422) runs a Flow search per scope | every reconciliation or payment on a large table triggers recomputes across the reconciliation chain, plus a Flow search per scope | narrow the depends, or compute only for companies with `l10n_fr_f10_enable_reporting`. | likely |
| P-113 | Medium | `l10n_gr_edi` | `ce/addons/l10n_gr_edi/models/res_company.py:63` | for each invoice element in the myDATA response it runs `account.move.search_count(l10n_gr_edi_mark ...)`, a per-line `account.tax.search(...)` and `res.partner.search(vat ...)`; the 90-day window is re-fetched every run | 3 or more queries per invoice and per line, repeated daily on a growing set | prefetch existing marks, taxes and partners in bulk with `IN` searches and cache them in dicts; use `mark>last` instead of `mark=0`. | likely |
| P-114 | Medium | `l10n_hk_hr_payroll` | `ee/l10n_hk_hr_payroll/models/hr_payslip.py:138` | `slip._get_previous_year_payslips(order=...)` runs a payslip search per slip (employee, 12-month window, struct) | a payrun of N slips does N or 2N searches, and the cost depends on payrun size | batch the previous-year payslip fetch per employee set and group in Python. | likely |
| P-115 | Medium | `l10n_hk_hr_payroll` | `ee/l10n_hk_hr_payroll/models/hr_payslip_worked_days.py:31` | `self.env['hr.payslip'].search([('employee_id','=',...),('date_from','<=',leave.date_from),...], limit=1)` per worked-days line that has `l10n_hk_leave_id` | one hr.payslip query per leave line in a stored compute, so a big payrun recomputes many lines | prefetch the validated payslips for all involved employees and dates in one search and look them up in a dict. | confirmed |
| P-116 | Medium | `l10n_hu_edi` | `ce/addons/l10n_hu_edi/models/account_move_send.py:45` | `search([('l10n_hu_edi_state','not in',final_states)])` with no limit, then `button_update_status` makes an API call per invoice in one transaction; the retrigger check `m.state not in final_states` compares the move state with EDI states, so it is always true | unbounded batch with no per-record commit, and the cron retriggers every 10 minutes | add a limit and batching with `_commit_progress`, and test `l10n_hu_edi_state` in the retrigger check. | likely |
| P-117 | Medium | `l10n_ke_edi_oscu_stock` | `ee/l10n_ke_edi_oscu_stock/models/stock_move.py:79` | `self.env['res.company'].search([('partner_id','=',partner.id)], limit=1)` per Kenyan stock.move that has a picking partner | one query per move in a stored compute on a large table | read all company partner ids once before the loop and test membership in a dict or set. | likely |
| P-118 | Medium | `l10n_ke_edi_oscu_stock` | `ee/l10n_ke_edi_oscu_stock/models/stock_move.py:308` | `search(moves_need_reporting_domain, order='date,id')` has no limit, followed by a Python `.filtered` with per-move validation and external sends | the first run after enabling, or a long outage, loads and processes the whole backlog of done moves in one cron call | add a limit or batch size and re-trigger the cron for the remainder. | likely |
| P-119 | Medium | `l10n_pe_reports_stock` | `ee/l10n_pe_reports_stock/wizard/stock_move_ple_report.py:153` | two `stock.move._read_group` calls (in/out) run for each product's first move in the PLE export | 2 aggregate queries per product, and a catalogue can have thousands of products | run one `_read_group` grouped by product_id and product_uom before the loop. | likely |
| P-120 | Medium | `l10n_pl_edi` | `ce/addons/l10n_pl_edi/models/account_move.py:458` | `for move in search([('l10n_pl_edi_status','=','sent')]): move.action_l10n_pl_edi_update_invoice_status()` | unbounded set with one KSeF HTTP call per move and no per-record commit | add a limit and `_commit_progress` batching. | likely |
| P-121 | Medium | `link_tracker` | `ce/addons/link_tracker/models/link_tracker.py:49` | stored `count` depends on `link_click_ids.link_id`; each new click triggers a `link.tracker.click._read_group([('link_id','in',self.ids)])` recompute and a write on the tracker row | click creation is a hot public path and cost grows with clicks per link, with row-lock contention on popular links | increment the counter atomically, or compute it lazily with `_read_group`. | likely |
| P-122 | Medium | `loyalty` | `ce/addons/loyalty/models/loyalty_reward.py:206` | `self.env['product.product'].search(reward._get_discount_product_domain())` with no limit per reward; `_compute_description` depends on this field | a reward with a broad domain loads the whole product catalog whenever a reward is created or edited (default 'enabled'; the config param `loyalty.compute_all_discount_product_ids` can disable it) | stop depending on the full set and use a limited or `search_count` check. | likely |
| P-123 | Medium | `lunch` | `ce/addons/lunch/models/lunch_order.py:82` | per order, `self.env['lunch.cashmove'].get_wallet_balance(order.user_id)`, which does `search_read([('user_id','=',user.id)], ['amount'])` on the cashmove report and sums in Python (lunch_cashmove.py:27); the `date` and `user_id` domains are unindexed | N full per-user history reads per kanban or list render | compute balances for all users with one `_read_group` and cache them per user in the compute. | likely |
| P-124 | Medium | `lunch` | `ce/addons/lunch/models/lunch_order.py:195` | for each line, `self._find_matching_lines({...})` when `state`, `note` or toppings change (merge_needed) | a bulk confirm or send of hundreds of orders issues one search per line | prefetch matching lines for all affected users and products in one search and match them in Python. | likely |
| P-125 | Medium | `marketing_card` | `ce/addons/marketing_card/models/mailing_mailing.py:34` | per draft mailing, `self.env[mailing.mailing_model_real].search(self._parse_mailing_domain())` fetches all recipients, then `search_count` on cards with `('res_id','in',recipients.ids)` | a non-stored compute loads the whole recipient set per mailing on form and list views | use `search_count` for the recipient total and a grouped card count, or store or lazily compute the value. | likely |
| P-126 | Medium | `mass_mailing` | `ce/addons/mass_mailing/models/mailing.py:288` | `search_count(mass_mailing._get_recipients_domain())` per mailing in a non-stored compute | a count over a possibly huge recipient model is run for every mailing shown in the list | use a stored field refreshed on change or a lazy, form-only count. | likely |
| P-127 | Medium | `mass_mailing` | `ce/addons/mass_mailing/models/mailing.py:1187` | the cron calls `mass_mailing._get_remaining_recipients()` per mailing, which builds the full recipient id list plus `mailing.trace` `search_read` on all traces. `_action_send_mail` (line 1111) calls it again | the recipient list and trace set are built twice per mailing, in an unbounded cron | compute once and pass `res_ids`, or use SQL anti-join or batch. | confirmed |
| P-128 | Medium | `microsoft_calendar` | `ce/addons/microsoft_calendar/models/res_users.py:119` | cron searches all users with `microsoft_calendar_rtoken` and loops `user._sync_microsoft_calendar()`, committing per user | sequential external HTTP calls per user with no limit or time budget can run past the cron timeout | use `_commit_progress` with a remaining-time check and batch the users. | likely |
| P-129 | Medium | `partner_commission` | `ee/partner_commission/models/purchase_order.py:27` | `account.move.search_count([('commission_po_line_id.order_id','in',purchase_order.ids)])` per PO, and the cron filters every draft commission PO with `p.invoice_commission_count > 0` after an unbounded search | one count query per draft commission PO in each cron run, on account.move | compute the counts with a single `_read_group` on account.move, grouped by PO. | likely |
| P-130 | Medium | `phone_validation` | `ce/addons/phone_validation/models/mail_thread_phone.py:222` | raw SQL `self.env.cr.execute(query % self._table)` returns every matching id into `[('id','in',[r[0] for r in res])]` | a "not in" search returns nearly every row of a large model (res.partner, leads) as a Python id list; the `%` formatting itself is safe because the table name comes from `self._table` | return a subquery domain (`Domain`/`SQL` `id in (...)`) instead of materialising ids. | likely |
| P-131 | Medium | `planning` | `ee/planning/models/planning_recurrency.py:76` | for each recurrence `_repeat_slot` runs `search_read` on planning.slot (line 137), a `search_count` (line 123), and work-interval computation | cron cost grows with the number of recurrences, and the loop is not batched or committed | batch the slot reads per resource and commit in chunks. | likely |
| P-132 | Medium | `planning` | `ee/planning/models/planning_slot.py:2668` | `planning.slot` searched on `resource_id in ...` plus `start_datetime`/`end_datetime`; none of the three fields has `index=True` (fields at lines 46, 64, 67) | the gantt progress bar runs on every gantt load, on a large slot table, and falls back to a sequential scan | index `resource_id` and the datetime fields. | likely |
| P-133 | Medium | `pos_enterprise` | `ee/pos_enterprise/models/pos_prep_display.py:83` | each display call searches all `pos.order` with open or closing sessions, or a future `preset_time`, with no limit, and is called inside per-display loops | repeated unbounded order scans per display in computes | scope the search to the display's pos configs or cache it across the recordset. | likely |
| P-134 | Medium | `pos_loyalty` | `ce/addons/pos_loyalty/models/loyalty_rule.py:42` | non-stored compute runs `self.env['product.product'].search(domain, order="id")` once per distinct rule key, with no limit | a rule whose product domain matches thousands of products loads all of them into `valid_product_ids`, which is part of the POS data load | store or cache the result, or send only the domain to the POS client. | likely |
| P-135 | Medium | `pos_platform_order` | `ee/pos_platform_order/models/product_template.py:49` | `self.filtered(lambda p: p.id in store._get_menu_products().ids)` | each lambda call runs a product.template search, so there is one search per product per store on product write | compute `store._get_menu_products().ids` once per store, before the filter. | confirmed |
| P-136 | Medium | `pos_urban_piper` | `ee/pos_urban_piper/controllers/main.py:167` | `pos.order` search on `('delivery_identifier', '=', ...)`, a Char field with no index (models/pos_order.py:25) | a sequential scan of the large pos.order table on every UrbanPiper webhook | add `index=True` (or btree_not_null) to `delivery_identifier`. | likely |
| P-137 | Medium | `pos_urban_piper` | `ee/pos_urban_piper/models/pos_urban_piper_request.py:188` | `product.write({'urban_piper_status_ids': [Command.create(...)]})` for each product after a successful sync | one write per product, scaling with catalog size | collect the vals and do a single batch create/write. | likely |
| P-138 | Medium | `pos_urban_piper_enhancements` | `ee/pos_urban_piper_enhancements/models/pos_order.py:19` | `self.search([('delivery_datetime','>',utcnow),('is_notified','=',False)])` with no limit, then a Python loop over the result; `delivery_datetime` is not indexed | a recurring cron scanning the large pos.order table | index `delivery_datetime` and apply the notify-time cutoff in the domain. | likely |
| P-139 | Medium | `project_timesheet_forecast` | `ee/project_timesheet_forecast/models/planning_slot.py:63` | `forecast.timesheet_ids = Timesheet.search(domain)` per slot | one account.analytic.line search per planning slot on a large table when slots are listed or ganttted | build one domain over all slots and group the results in Python. | confirmed |
| P-140 | Medium | `quality_control` | `ee/quality_control/models/stock_lot.py:17` | `search_count` per lot | one count query per lot whenever these fields are read for several lots | use `_read_group` over all lots. | likely |
| P-141 | Medium | `sale_stock_renting` | `ee/sale_stock_renting/models/sale_order_line.py:65` | two `stock.move.line._read_group` calls for each rental serial-tracked line, plus per-lot `quant_ids.filtered` | queries on the large stock.move.line table per line in a compute | group over all lines' lots in one pass. | likely |
| P-142 | Medium | `sale_subscription` | `ee/sale_subscription/models/product_template.py:128` | `template._get_recurring_pricing(...)` per template, which does `product.pricelist.item.search(domain, order=order)` | a search per template whenever the computed field is read for a template list | batch the pricelist item lookup. | likely |
| P-143 | Medium | `sale_subscription` | `ee/sale_subscription/models/sale_order.py:2277` | `self.search(parameters['domain'])` with no limit, then mail and `set_close` per subscription with no batching or commit | a large overdue set runs as one long transaction and risks a cron kill | process in batches with `_commit_progress`. | likely |
| P-144 | Medium | `sale_timesheet` | `ce/addons/sale_timesheet/controllers/portal.py:78` | `request.env['account.move'].sudo().search(['/', ('name', 'ilike', search), ('id', 'ilike', search)])` with no limit | a portal user can trigger an unbounded sudo ilike scan of all invoices | add a limit or use `_search` and subqueries, and drop the id ilike. | likely |
| P-145 | Medium | `spreadsheet_account` | `ce/addons/spreadsheet_account/models/account.py:126` | `MoveLines._read_group(domain, ...)` once per args entry | each formula cell triggers its own aggregate on account.move.line | group formulas by shared domain or use a single grouped query. | likely |
| P-146 | Medium | `stock_account` | `ce/addons/stock_account/models/product.py:675` | for fifo, `product._with_valuation_context().qty_available` and `product.total_value` per product | each product gets its own quant query when a done move updates the standard price | batch the quantities as the average branch does. | likely |
| P-147 | Medium | `stock_picking_batch` | `ce/addons/stock_picking_batch/models/stock_picking_batch.py:120` | per batch, `stock.picking.search(domain)` by company, state and type with no limit | it fetches all open pickings in the company for every batch record that is displayed | use a domain on the field instead of a computed id list. | likely |
| P-148 | Medium | `survey` | `ce/addons/survey/controllers/main.py:866` | `survey.user_input.line.search([('user_input_id', 'in', user_inputs_query)])` with no limit | the results page loads every line of every filtered answer into memory, so it scales with participants times questions | aggregate with `_read_group`, or paginate. | likely |
| P-149 | Medium | `timesheet_grid` | `ee/timesheet_grid/models/res_company.py:116` | `account.analytic.line.search(Domain.AND([[('company_id','=',company.id)], timesheet_domain])).mapped('user_id')` | the cron loads every timesheet line of the last 3 months for each company just to get distinct users | use `_read_group` on user_id. | likely |
| P-150 | Medium | `timesheet_grid` | `ee/timesheet_grid/models/res_company.py:178` | for each approver user and each company, `account.analytic.line.with_user(user).search(...)` with no limit, used only as `if timesheets_to_validate` | users x companies unbounded searches on the timesheet table, each running ir.rule filtering | use `limit=1` or `search_count`. | likely |
| P-151 | Medium | `website_blog` | `ce/addons/website_blog/controllers/main.py:265` | `all_post = BlogPost.search(blog_post_domain)` loads every post of the blog on each public post view, only to find the next post id | cost grows with posts per blog on a public hot page | query the next post with `limit=1` and an order/offset domain. | likely |
| P-152 | Medium | `website_crm_partner_assign` | `ce/addons/website_crm_partner_assign/models/crm_lead.py:197` | for each lead, cascading unbounded `Partner.search([...])` calls, then a `res_partner` `ORDER BY distance` SQL scan as the last fallback | a per-lead full-table scan when assigning many leads | add a limit and weights via SQL, and batch by country. | likely |
| P-153 | Medium | `website_event_track` | `ce/addons/website_event_track/controllers/event_track.py:128` | `search(search_domain, order='is_published desc, date asc')` has no limit, followed by a per-day `filtered(lambda track: ...)`, which is O(days x tracks) | a public agenda page for large events | bound or paginate, and group by day once in a dict. | likely |
| P-154 | Medium | `website_forum` | `ce/addons/website_forum/controllers/website_forum.py:700` | the user profile page runs unbounded searches for all questions, all answers, `Followers.sudo().search` plus the followed posts, favourites and `Vote.search(...)`. The `[:post_display_limit]` slice is applied after the full search, and not at all for high-karma users | heavy public profile page for power users | use limit/offset or counts, and paginate. | likely |
| P-155 | Medium | `website_sale_stock` | `ce/addons/website_sale_stock/models/product_product.py:52` | `self.search([('stock_notification_partner_ids', '!=', False)])` with no limit, then per product and per partner it renders QWeb, runs `mail.mail.create` and `mail.send()` inline | the whole backlog of notifications is processed in one transaction with no batching or progress commit, so a large backlog blocks the worker | batch the search and commit progress with `_commit_progress`, or queue the mails instead of sending them inline. | likely |
| P-156 | Medium | `website_slides` | `ce/addons/website_slides/controllers/main.py:217` | `slide.slide.sudo().search([('channel_id','=',channel.id)])` loads every slide, then runs `slide_partner.read()[0]` for each `slide.slide.partner` in a loop | this is an N+1 on an interactive route, and a course can have hundreds of lessons | use one `search_read` or `read` over all slide_partners instead of calling `read()` per record. | likely |
| P-157 | Medium | `website_studio` | `ee/website_studio/controllers/main.py:60` | `request.env['ir.ui.view'].search([('type','=','qweb')])` then `.filtered(lambda v: self._is_editable_form(v, res_model))` | it loads every qweb view and checks each arch on each Studio call | pre-filter in SQL with `arch_db ilike 'website_form'` or cache the result. | likely |
| P-158 | Low | `account` | `ce/addons/account/models/account_payment.py:11` | `date = fields.Date(default=..., required=True, tracking=True)` has no index, and no composite index on date exists in the model (only `(journal_id, company_id)` indexes at lines 204-205). | the default list ordering of a large payments table has to sort without an index. | add `index=True` on `date`, or a `models.Index("(date desc, name desc)")`. | likely |
| P-159 | Low | `account` | `ce/addons/account/models/res_partner_bank.py:297` | `for vals in vals_list: ... self.env['res.partner.bank'].search([('active','=',False),('partner_id','=',partner_id),('acc_number','=',acc_number)])`. | this is one search per created record, so a bulk import of bank accounts issues N searches, and `partner_id` is not indexed in the scan's view of the model. | do one search with `partner_id in` and `acc_number in` over all vals, then check pairs in Python. | likely |
| P-160 | Low | `stock` | `ce/addons/stock/models/product_strategy.py:153` | for each putaway rule it loops over `child_locations`, calling `location.quant_ids.filtered(...)` and `_check_can_be_used` | a warehouse with many bins makes this loop run per move line on the receipt and reservation path | prefetch quants per location and limit the candidates. | likely |
| P-161 | Low | `stock` | `ce/addons/stock/models/stock_move.py:2226` | `move_dest_ids.write({...})` inside `for move in moves_to_cancel` | one write per move when cancelling large pickings or manufacturing orders | collect the destination moves and write once. | likely |
| P-162 | Low | `stock` | `ce/addons/stock/models/stock_quant.py:283` | `self._gather(..., strict=True)` per vals entry | one search per row when bulk-applying inventory | batch the gather for all vals. | likely |
| P-163 | Low | `stock` | `ce/addons/stock/report/stock_traceability.py:209` | `self._get_move_lines(line)`, a search-based walk, per line | unfolding a lot with many lines runs one traversal per line | batch by lot. | likely |
| P-164 | Low | `mrp` | `ce/addons/mrp/models/mrp_bom.py:752` | per BoM line, `product.document.search_count(...)` on product and template | one query per BoM line on the BoM form | use `_read_group` over all lines' product and template ids. | likely |
| P-165 | Low | `mrp` | `ce/addons/mrp/models/mrp_production.py:2806` | per serial-tracked byproduct move line, a helper runs two `stock.move.line.search_count` calls | many serial byproduct lines at mark-done issue repeated counts on the big move line table | collect all lots and run one grouped query. | likely |
| P-166 | Low | `mail` | `ce/addons/mail/models/discuss/discuss_channel_member.py:383` | cron does `self.search([("mute_until_dt", "<=", now)])` with no limit, then `write` and `_notify_mute` | mute_until_dt is unindexed on a large member table, and the bus notification is sent for every expired member | add an index (btree_not_null) on mute_until_dt and batch the cron. | likely |
| P-167 | Low | `mail` | `ce/addons/mail/models/mail_message_schedule.py:46` | cron runs `search([('scheduled_datetime', '<=', datetime.utcnow())])` with no limit and sends all of them in one run | a backlog makes one unbounded cron transaction, and scheduled_datetime is unindexed | add a limit or batch with `_commit_progress`, and index scheduled_datetime. | likely |
| P-168 | Low | `mail` | `ce/addons/mail/models/mail_thread.py:2640` | `for subset in [self] if template else self:` creates a composer and sends once per record when there is no template | one composer create and send per record on large recordsets | batch the records into one composer with per-record bodies. | likely |
| P-169 | Low | `mail` | `ce/addons/mail/models/mail_thread.py:2718` | `for record in self:` creates a `mail.compose.message` and calls `composer._action_send_mail()` per record when a template is used | queries scale linearly with the number of records | use one composer with `default_res_ids=self.ids`, as the sibling method does. | likely |
| P-170 | Low | `point_of_sale` | `ce/addons/point_of_sale/models/pos_order.py:140` | `self.env[params.comodel_name].search([('uuid','in',uuids)])` inside nested loops over the uuid mapping, called per order from `sync_from_ui` | searches multiply per order and per field on the hot POS sync path | collect all uuids per model first and do one search per model. | likely |
| P-171 | Low | `point_of_sale` | `ce/addons/point_of_sale/models/pos_session.py:253` | `self.env['pos.payment']._read_group(captured_cash_payments_domain, ...)` once per session | one aggregate query per session row when a session list is read | group by session in a single `_read_group`. | likely |
| P-172 | Low | `point_of_sale` | `ce/addons/point_of_sale/static/src/app/utils/use_idle_timer.js:31` | `setInterval(..., 1000)` inside the hook, never cleared | each remount of the component adds another 1-second timer | `onWillDestroy(() => clearInterval(id))`. | likely |
| P-173 | Low | `web_studio` | `ee/web_studio/controllers/main.py:824` | `request.env[model_name].search([(field_name,'not in',selection_values)])` with no limit, then `records.write(...)` | editing a selection field loads and rewrites all affected business records in one request | use `search_count` first, then do the write with an SQL update or in batches. | likely |
| P-174 | Low | `product` | `ce/addons/product/models/product_attribute.py:63` | stored many2many computed from all attribute lines | attributes used by many templates rewrite a large relation on recompute | make it non-stored, or use a related search. | likely |
| P-175 | Low | `product` | `ce/addons/product/models/product_template.py:590` | `template.write(related_vals)` inside the per-template loop | one write per template on import or mass create | group templates by identical vals and write once. | likely |
| P-176 | Low | `product` | `ce/addons/product/models/product_template.py:866` | `self.env['product.combo.item'].search([('product_id','=',variant.id)])` for each unlinked variant | one search per removed variant | one `search([('product_id','in',variants.ids)])`. | likely |
| P-177 | Low | `sale` | `ce/addons/sale/models/sale_order.py:1312` | `self.search([('pending_email_template_id', '!=', False)])` with no limit, on an unindexed Many2one | this is a sequential scan of sale.order on each cron run. The loop is time-budgeted through `_commit_progress`. | use `index='btree_not_null'` on the field and add a limit or batch. | likely |
| P-178 | Low | `purchase` | `ce/addons/purchase/models/account_invoice.py:188` | `move.mapped('line_ids.purchase_line_id.order_id')` per move before and after every write | every write on account.move reads all lines, even for unrelated fields | run only when `line_ids` is in vals. | likely |
| P-179 | Low | `purchase` | `ce/addons/purchase/models/purchase_order.py:1143` | `search([... 'purchase', acknowledged False, receipt_reminder_email True])` with no limit, then `.filtered(lambda p: p.mapped('order_line.product_id.product_tmpl_id.type') != ['service'])` per order | reminder runs load every confirmed unacknowledged PO, with no date filter in the domain | filter by date and service type in the domain. | likely |
| P-180 | Low | `hr` | `ce/addons/hr/models/hr_employee.py:361` | `version.write(...)` per created employee, and `partner.write(vals)` per employee in the inverse | N writes on bulk employee import or mass edit | group the vals and write in batches where the values are identical. | likely |
| P-181 | Low | `crm` | `ce/addons/crm/models/crm_lead.py:1133` | `self._stage_find(domain=[('is_won','=',True)], limit=None)` is called inside `for lead in self` | the same stage query is repeated per lead on mass Mark Won | hoist the call out of the loop. | likely |
| P-182 | Low | `website` | `ce/addons/website/models/website.py:1670`<br>`ce/addons/website/models/ir_http.py:465` | `for record in Model.search(domain)` has no limit, for every model converter in the sitemap and page-suggestion walk | sitemap or suggestion on a big catalog or blog loads every record | iterate in batches with limit/offset, or search ids and read in chunks. | likely |
| P-183 | Low | `website_sale` | `ce/addons/website_sale/controllers/main.py:209` | `ProductTemplate.with_context(prefetch_fields=False).search(dom)` loads all published products | large catalogs make sitemap regeneration heavy (already mitigated by prefetch off and the sitemap cache) | batch. | likely |
| P-184 | Low | `project` | `ce/addons/project/models/project_project.py:1224` | loops per project and per task with `message_subscribe` and `message_unsubscribe` | a project with many tasks is slow when its privacy changes (rare admin action) | batch the follower operations. | likely |
| P-185 | Low | `project` | `ce/addons/project/models/project_task.py:1199` | `task.write(computed_vals)`, `message_subscribe`, `_portal_ensure_token` and `write({'child_ids':...})` inside per-task loops | per-task queries on bulk task create (import, template copy) | batch these writes and subscriptions. | likely |
| P-186 | Low | `project` | `ce/addons/project/models/project_task_type.py:230` | `stage.project_ids.task_ids._send_task_rating_mail()` for every periodic stage, with `commit()` per stage | all tasks of a stage are mailed inside one transaction (the commit per stage is intentional) | chunk the tasks with a progress marker. | likely |
| P-187 | Low | `base` | `ce/odoo/addons/base/models/ir_attachment.py:123` | `for attach in self: attach.write({'raw': attach.raw, 'mimetype': attach.mimetype})` | force-storage migration rewrites every attachment in one transaction | process in batches with commits. | likely |
| P-188 | Low | `base` | `ce/odoo/addons/base/wizard/base_partner_merge.py:678` | `for line in self.line_ids: self._merge(...); line.unlink(); self.env.cr.commit()`, and `_process_query` runs `search` plus per-model SQL for each duplicate group | auto-merge runs every duplicate group, each with generic FK updates over all tables, in one long admin request | run it as a cron or queued job with progress and a time budget. | likely |
| P-189 | Low | `account_bank_statement_import_qif` | `ee/account_bank_statement_import_qif/models/account_journal.py:91` | for each payee line, `self.env['res.partner.bank'].search([('partner_id.name','=',name)], limit=1)` | this is one query per transaction, joined to res.partner on an unindexed name match, so a large QIF file means thousands of searches | cache the result per distinct payee name, or batch-resolve the names up front. | likely |
| P-190 | Low | `account_budget_purchase` | `ee/account_budget_purchase/models/purchase_order_line.py:53` | `self.grouped(get_domain).items()` followed by `self.env['budget.line'].search(list(domain))` for each group | lines are grouped by domain, but the domain includes the order date and analytic keys, so on a large PO the search count grows with the number of distinct combinations | combine the groups into one search on date and analytic fields and bucket the results in Python. | likely |
| P-191 | Low | `account_edi` | `ce/addons/account_edi/models/account_edi_document.py:242` | `self.search([('state','in',('to_send','to_cancel')),('move_id.state','=','posted'),('blocking_level','!=','error')])` with no limit. | the search loads every pending document into memory. It is only capped afterwards by `job_count`, so a backlog (for example when the EDI service is down) makes it load a large set on each cron run. | pass `limit=job_count` (or a batch size) to the search and re-trigger the cron while documents remain. | likely |
| P-192 | Low | `account_online_synchronization` | `ee/account_online_synchronization/models/account_journal.py:124` | `self.search([('account_online_account_id','!=',False)])` with no limit, then `_fetch_online_transactions` runs `manual_sync()` and `cr.commit()` for each journal in turn | an external bank API call is made sequentially for every linked journal in one cron run, so with many journals it can hit the cron time limit. Progress is committed per journal, but there is no batch limit or resume point | process a bounded batch ordered by last sync, and use `_commit_progress` and `_trigger` to continue. | likely |
| P-193 | Low | `account_sepa_direct_debit` | `ee/account_sepa_direct_debit/models/account_batch_payment.py:62` | `batch._get_all_used_mandates()` runs per batch inside `for batch in self` | one query per batch when computing over a list | compute the used-mandate counts once for all batches with a single read_group. | likely |
| P-194 | Low | `appointment` | `ee/appointment/models/appointment_booking_line.py:12` | `_order = "event_start desc, id desc"` with `event_start` not indexed | large booking-line tables sort slowly | add `index=True` to `event_start`. | likely |
| P-195 | Low | `appointment` | `ee/appointment/models/appointment_type.py:1556` | the helper is called per slot with prefetched bookings, so the work is CPU per slot | cost grows with the slot count over the date range | hoist the per-slot work out of the loop. | likely |
| P-196 | Low | `approvals` | `ee/approvals/models/approval_approver.py:66` | `self.mapped('request_id.approver_ids.user_id')` inside `for approver in self` | the work is quadratic in the number of records | use `approver.request_id.approver_ids.user_id`, or compute once per request. | likely |
| P-197 | Low | `approvals` | `ee/approvals/models/approval_request.py:318` | `self.env['hr.employee'].search([('user_id','=',...),...], limit=1)` per request | one query per request whenever approvers are recomputed | prefetch employees by user in one search. | likely |
| P-198 | Low | `base_vat` | `ce/addons/base_vat/models/res_country.py:14` | `account.fiscal.position` `search(..., limit=1)` per country in a non-stored compute | it is one query per country, which only costs when many countries are read together | use one `_read_group` over `country_id`. | likely |
| P-199 | Low | `data_cleaning` | `ee/data_cleaning/models/data_merge_group.py:116` | `merge_records` runs per group, and the cron does `search([])` over all groups, though it is batched and committed | cost grows with group count | add a search limit and a progress mechanism. | likely |
| P-200 | Low | `documents` | `ee/documents/models/documents_document.py:1981` | `write` per document inside copy and create loops | one write per record on bulk copies and uploads | batch the writes. | likely |
| P-201 | Low | `equity` | `ee/equity/models/equity_transaction.py:167`<br>`ee/equity/models/equity_valuation.py:50`<br>`ee/equity/controllers/portal.py:94` | per-record `equity.cap.table` or transaction searches in computes, and the portal chart runs one cap-table search per chart date point | queries scale with the number of records in the compute or the number of chart points | batch the searches. | likely |
| P-202 | Low | `esg` | `ee/esg/models/account_move_line.py:15` | a stored compute on `account.move.line` with wide depends | it triggers recomputation on a huge table | narrow the depends. | likely |
| P-203 | Low | `esg_csrd` | `ee/esg_csrd/models/esg_metric.py:279` | `ir.attachment.search([('res_id','=',metric.id),...])` per metric | one query per metric on list views | group the search by `res_id` across all metrics. | likely |
| P-204 | Low | `event` | `ce/addons/event/models/res_partner.py:25` | `search_count([('registration_ids.partner_id','child_of', partner.ids)])` per partner | one join query per partner when many partners are read at once | use one `_read_group` over `partner_id` and map the counts. | likely |
| P-205 | Low | `gamification` | `ce/addons/gamification/models/gamification_challenge.py:424` | `for user_id in (participant_user_ids - user_with_goal_ids): Goals.create(values)` | one create per participant per line instead of a single `create(list)` | build a vals_list and call create once. | likely |
| P-206 | Low | `gamification` | `ce/addons/gamification/models/gamification_challenge.py:770` | `Goals.search([...('user_id','=',user.id)...])` per user in `self.user_ids`, and per-user `_get_serialized_challenge_lines` plus `message_notify` | one query per participant at challenge end and on personal reports | search the goals once with `user_id in user_ids` and group them by user. | likely |
| P-207 | Low | `helpdesk` | `ee/helpdesk/models/mail_message.py:72` | `ticket.write({})` per message in the loop | bulk message creation does one write per message. | collect the tickets and write once. | likely |
| P-208 | Low | `helpdesk_sale_timesheet` | `ee/helpdesk_sale_timesheet/models/helpdesk_ticket.py:96` | `sale.order.line.search(domain, limit=1)` per distinct customer domain, cached only by domain string | a bulk ticket create with many distinct customers runs N searches on a large table. | batch the lookup by partner. | likely |
| P-209 | Low | `hr_attendance` | `ce/addons/hr_attendance/models/hr_attendance.py:276` | `attendances.mapped(lambda att: att.employee_id.sudo()._get_version(att.date))` makes a version lookup for every attendance. | this runs on every batch create or write of attendances. | cache versions per employee and date range. | likely |
| P-210 | Low | `hr_attendance` | `ce/addons/hr_attendance/models/hr_employee.py:197` | runs `search(..., limit=1)` per employee inside the loop of a stored compute. | bulk attendance changes recompute one query per employee. | use one `_read_group` with `check_in:max` over all employees. | likely |
| P-211 | Low | `hr_expense` | `ce/addons/hr_expense/models/hr_expense.py:677` | `account.payment.method.line.search(...)` per expense when the company has no allowed list. | this is a list/form N+1. | search once per company. | likely |
| P-212 | Low | `hr_expense` | `ce/addons/hr_expense/models/hr_expense.py:1039` | `self.search([('state','=','submitted')])` has no limit, and the default order is `date desc` on an unindexed date. | the cron mails all submitted expenses, and a backlog is unbounded. | restrict to the new window, or batch. | likely |
| P-213 | Low | `hr_expense` | `ce/addons/hr_expense/models/hr_expense.py:1461` | per-expense `_validate_distribution` and `write` in the loop. | this is N writes and validations on bulk approval. | write once on the filtered recordset; validate per distinct key. | likely |
| P-214 | Low | `hr_expense_extract` | `ee/hr_expense_extract/controllers/main.py:11`<br>`ee/hr_recruitment_extract/controllers/main.py:12` | public webhook searches `extract_document_uuid` (a Char with no index on iap_extract/models/extract_mixin.py:52) on hr.expense / hr.applicant | each webhook call scans a transactional table. | add `index='btree_not_null'` to `extract_document_uuid`. | likely |
| P-215 | Low | `hr_fleet` | `ce/addons/hr_fleet/models/fleet_vehicle.py:73` | runs `employee.search([('work_contact_id','=',...)], limit=1)` and a second search per vehicle. | this is 1-2 queries per vehicle on list/kanban loads. | batch-search the employees by `work_contact_id in drivers`. | likely |
| P-216 | Low | `hr_holidays` | `ce/addons/hr_holidays/models/hr_version.py:38` | each vals or version runs its own `hr.leave.search`. | bulk contract imports or edits issue N searches. | prefetch the leaves for all employees at once. | likely |
| P-217 | Low | `hr_payroll` | `ee/hr_payroll/controllers/main.py:32` | `_render_qweb_pdf` per payslip for an arbitrary `list_ids`, inside one HTTP request (hit #110; #109 is FP because it is `browse`) | a large selection exceeds the request time limit. | cap the selection or queue the job, as `_cron_generate_pdf` does. | likely |
| P-218 | Low | `hr_payroll` | `ee/hr_payroll/models/hr_payslip.py:447` | `payslip.write({...basic_wage, gross_wage, net_wage, employer_cost})` inside a stored compute loop, and `payslip.write({'state':'draft','compute_date':today})` per payslip | it does one write per payslip and re-triggers the modified/recompute machinery on a batch. | assign the fields on the record, or write once per batch. | likely |
| P-219 | Low | `hr_payroll` | `ee/hr_payroll/models/hr_payslip.py:1797` | `search([('state','in',...),('queued_for_pdf','=',True)])` and `search([('pdf_to_generate','=',True)])` have no limit, then slice `[:30]` and compare `len(...) > BATCH_SIZE` | the full queue of ids is read on every trigger, though only 30 are processed. | use `limit=BATCH_SIZE+1`. | likely |
| P-220 | Low | `hr_payroll` | `ee/hr_payroll/models/hr_rule_parameter.py:117` | per parameter, `search([... ('condition_python','like',"'"+code+"'") ...])` on the rule Python text | a non-stored compute with LIKE scans, so a parameter list view does one scan per row. | make it a single search or a lazy stat button, not a per-record compute. | likely |
| P-221 | Low | `hr_payroll` | `ee/hr_payroll/models/hr_version.py:317` | `for version_sudo in self.sudo(): version_sudo._recompute_payslips(...)` runs a payslip search plus `action_refresh_from_work_entries` for every version | a mass wage write, such as the index wizard, runs N searches and refreshes. | batch the payslip search across versions (`version_id in self.ids`). | likely |
| P-222 | Low | `hr_recruitment` | `ce/addons/hr_recruitment/models/hr_applicant.py:587` | runs `stage.search(..., limit=1)` per applicant that has no stage. | this is N queries on import or bulk create. | search once per job id. | likely |
| P-223 | Low | `hr_recruitment` | `ce/addons/hr_recruitment/models/hr_job.py:71` | stored `extended_interviewer_ids` and `no_of_hired_employee` depend on `application_ids.*`. | any applicant change recomputes the job by scanning all its applications. | use read_group-based computes and narrow the dependencies. | likely |
| P-224 | Low | `hr_referral` | `ee/hr_referral/models/hr_applicant.py:108` | `hr.recruitment.stage.search([...'/',('job_ids','=',False),('job_ids','=',applicant.job_id.id)])` per applicant, with no per-job cache | N searches in a non-stored compute that is among the readable referral fields. | cache stages by job within the call. | likely |
| P-225 | Low | `hr_skills` | `ce/addons/hr_skills/models/hr_employee.py:93` | the cron loads all employees on certification jobs and calls `activity_schedule` per missing activity. | this is unbounded work in one transaction. | batch the cron. | likely |
| P-226 | Low | `hr_work_entry` | `ce/addons/hr_work_entry/models/hr_work_entry.py:217` | searches validated entries by `date` range and company, with no index on `date` or `company_id`. | it runs on work-entry generation over a large table. | index `date`, or narrow the domain by employee ids. | likely |
| P-227 | Low | `im_livechat` | `ce/addons/im_livechat/models/discuss_channel.py:529` | the autovacuum does an unbounded search on `livechat_end_dt = False` and `last_interest_dt <= '-1d'`, then a bulk write. | the first run after a backlog loads and writes every stale session. | add `limit` with a re-trigger, and index the date fields. | likely |
| P-228 | Low | `industry_fsm_report` | `ee/industry_fsm_report/models/project_task.py:103` | `Worksheet.search_count([('x_project_task_id','in',record.ids)])` per task | one query per task when the field is read on a list or kanban. | `_read_group` per worksheet model. | likely |
| P-229 | Low | `l10n_au_hr_payroll_account` | `ee/l10n_au_hr_payroll_account/models/hr_payslip.py:42` | `rec.has_superstream = bool(rec._get_superstreams())`, and `_get_superstreams` runs `search([("payslip_id","in",self.ids)])` | non-stored compute that does one search per payslip row when the field is displayed | use a single `_read_group` or search over `self.ids` outside the loop. | likely |
| P-230 | Low | `l10n_au_hr_payroll_account` | `ee/l10n_au_hr_payroll_account/models/res_company.py:207` | per employee or combo it calls `_get_ytd_template_vals`, which runs `hr.salary.rule.search([struct_id, code=BASIC], limit=1)` | this is N small queries for the whole employee base in a one-off setup | cache the BASIC rule per `struct_id`, or fetch all rules once. | likely |
| P-231 | Low | `l10n_au_hr_payroll_account` | `ee/l10n_au_hr_payroll_account/wizard/l10n_au_payroll_finalisation.py:176` | per wizard line it searches `l10n_au.payslip.ytd` and `hr.payslip` with `("employee_id","=",rec.employee_id.id)` | 2 queries per employee line, hundreds of lines at EOFY | run one search with `employee_id in lines.employee_id.ids` and group in Python. | likely |
| P-232 | Low | `l10n_au_hr_payroll_api` | `ee/l10n_au_hr_payroll_api/models/l10n_au_audit_log.py:20` | `self.sudo().search([("company_id.partner_id.country_code","=","AU")])` with no limit, then sends all `log_description` values in a single IAP request per company | logs pile up when sync fails, so the cron search and payload grow without bound | batch with a limit and re-trigger the cron. | likely |
| P-233 | Low | `l10n_be_hr_contract_salary` | `ee/l10n_be_hr_contract_salary/controllers/main.py:194` | `fleet.vehicle.sudo().search(version._get_available_vehicles_domain(...)).filtered(...).sorted(key=total_depreciated_cost)` for cars and bikes with no limit | the offer page loads the whole available fleet and sorts on a computed field on each request | add a limit, or sort and filter in the database. | likely |
| P-234 | Low | `l10n_be_hr_payroll_dimona_auto` | `ee/l10n_be_hr_payroll_dimona_auto/models/l10n_be_dimona_period.py:39` | each record runs `hr.employee.with_context(active_test=False).search([('niss','=',...)], limit=1)` plus a dimona period or relation search by name; `niss` is stored but not indexed | a bulk sync of N Dimona records costs 2N searches, each scanning employees | index `niss` and prefetch employees by niss for the whole batch. | likely |
| P-235 | Low | `l10n_be_hr_payroll_fleet` | `ee/l10n_be_hr_payroll_fleet/models/hr_version.py:237` | `self.env['fleet.vehicle'].sudo().search_count(version._get_available_cars_domain())` per version | non-stored compute does one count per version row when shown in a list | use a single `_read_group`, or compute it only on the form. | likely |
| P-236 | Low | `l10n_be_pos_blackbox_hr` | `ee/l10n_be_pos_blackbox_hr/models/pos_config.py:12` | `hr.employee.search(self._employee_domain(self.env.uid))` per config, then `emp.sudo().l10n_be_insz_or_bis_number` per employee | unbounded employee scan with a per-employee sudo read, repeated for each config | search directly for employees missing the number, and hoist the search out of the config loop. | likely |
| P-237 | Low | `l10n_br_edi_pos` | `ee/l10n_br_edi_pos/models/pos_order.py:246` | domain `[('l10n_br_edi_triggered_user_id','!=',False), ('l10n_br_edi_processed_by_cron','=',False)]` plus a `search_count`, both on an unindexed Many2one | every cron run scans the large `pos.order` table | set `index='btree_not_null'` on `l10n_br_edi_triggered_user_id`. | likely |
| P-238 | Low | `l10n_cl_edi` | `ee/l10n_cl_edi/models/account_move.py:1003` | unbounded `self.search([...])` (the second joins `partner_id.country_id.code`), then a network call and `cr.commit()` per move | cron runtime scales with the backlog | add a limit and re-trigger. | likely |
| P-239 | Low | `l10n_es_stock` | `ce/addons/l10n_es_stock/models/ir_attachment.py:13` | `search_count([('l10n_es_deca_attachment_ids','in',attachment.ids)])` for each attachment | one query per attachment in a non-stored compute | use a single `_read_group` over the pickings. | likely |
| P-240 | Low | `l10n_in_hr_payroll` | `ee/l10n_in_hr_payroll/wizard/l10n_in_labour_welfare_fund_wizard.py:23` | the wizard does `wizard.line_ids = [(0,0,{...})]` once per employee, and each line `create()` runs `hr.payslip.search([('employee_id','in',...),('state','=','paid')])` | it does one payslip search and one write per employee in the company | build one `Command.create` list and assign it once, so `create()` runs once. | likely |
| P-241 | Low | `l10n_in_reports` | `ee/l10n_in_reports/models/account_move.py:218` | `self.search(domain)` with no limit over all draft IRN moves of enabled companies, then batches of job_count with a commit each | the whole candidate set is loaded in one call, although processing is batched | add a limit and re-trigger the cron for the remainder. | likely |
| P-242 | Low | `l10n_it_edi` | `ce/addons/l10n_it_edi/models/account_move.py:1251` | per proxy user, `self.search([... l10n_it_edi_transaction != False, WAITING_STATES / forwarded + PA index ilike '______'])` with no limit, then `_l10n_it_edi_update_send_state` | unbounded set of pending moves; `forwarded` moves with PA partners may stay pending indefinitely | add a limit and `_commit_progress` batching. | likely |
| P-243 | Low | `l10n_it_edi` | `ce/addons/l10n_it_edi/models/account_move.py:1815` | per `DettaglioLinee` element the import helper searches taxes (e.g. `_l10n_it_edi_search_tax_for_import` at 2054) | tax searches per bill line during SdI import | cache the tax lookup per (company, percent, domain) during one import. | likely |
| P-244 | Low | `l10n_jo_edi` | `ce/addons/l10n_jo_edi/models/account_move.py:120` | per move, `account.journal.search([...type, company_id, inbound_payment_method_line_ids != False], limit=1)` | N identical journal searches on batch create or import of account.move | group moves by (expected_type, company) and search once per group. | likely |
| P-245 | Low | `l10n_ke_edi_oscu` | `ee/l10n_ke_edi_oscu/models/product.py:435` | `existing_codes.mapped('code')` is re-evaluated inside the comprehension (`if code not in existing_codes.mapped('code')`), once per fetched item; the notices cron has the same pattern at :43 | quadratic in the size of the fetched code list, which is thousands on a first run | compute the code set once before the comprehension. (The hit at :43 is merged here; the TSV rows are #46/#47 for product.py and #43 as BOUNDED for the notices cron, so only product.py is a finding.) | likely |
| P-246 | Low | `l10n_latam_check` | `ce/addons/l10n_latam_check/models/account_payment.py:172` | per new check, `same_checks.search([...company, bank, issuer_vat, name, payment state...], limit=1)` | one query per check on every change of the depends in a form compute | batch with an OR domain, or search only when the key fields change. | likely |
| P-247 | Low | `l10n_latam_invoice_document` | `ce/addons/l10n_latam_invoice_document/models/account_move.py:229` | per move, `l10n_latam.document.type.search(rec._get_l10n_latam_documents_domain())` | N searches over account.move on batch create or import | cache by domain key within the compute. | likely |
| P-248 | Low | `l10n_mx_edi` | `ee/l10n_mx_edi/models/account_move.py:719` | `move._l10n_mx_edi_get_refund_original_invoices()` is called per out_refund move and does an `account.move.search` by uuid each time | this is one query per refund in a stored compute | collect the origin uuids for all refunds and search once. | likely |
| P-249 | Low | `l10n_mx_edi_stock` | `ee/l10n_mx_edi_stock/models/stock_picking.py:363` | `picking.search([('l10n_mx_edi_cfdi_origin','=like','04/<uuid>%'),...], limit=1)` per picking with a uuid, on an origin field with no index | a sequential scan of stock.picking per displayed record with a uuid | index the origin field (trigram or btree_not_null) or make the lookup batched. | likely |
| P-250 | Low | `l10n_mx_hr_payroll_account_edi` | `ee/l10n_mx_hr_payroll_account_edi/models/hr_payslip.py:104` | `payslip.search([('l10n_mx_edi_cfdi_origin','=like','04/<uuid>%'),...], limit=1)` per Mexican payslip with a uuid | one search per payslip, and a plain btree index may not serve the `=like` prefix match | batch the lookup, or use a trigram index on the origin field. | likely |
| P-251 | Low | `l10n_my_edi` | `ce/addons/l10n_my_edi/controllers/portal.py:14` | `l10n_my_edi.industry_classification'].sudo().search([])` on every /my/account render | loads about 1k classification records and renders them as options on each page view | lazy-load or cache the options, or restrict the search. | likely |
| P-252 | Low | `l10n_my_edi` | `ce/addons/l10n_my_edi/models/myinvois_document.py:35` | `_order = "myinvois_issuance_date desc, id desc"` and `search([... ('myinvois_issuance_date','<=',...)], limit=1)` on an unindexed Date | sequential scan or sort of the documents table on every name computation and default list | add `index=True` to `myinvois_issuance_date`. | likely |
| P-253 | Low | `l10n_se_sie_import` | `ee/l10n_se_sie_import/wizard/import_wizard.py:624` | `corr_moves.filtered(lambda x: x.ref == move['ref'] and x.date.isoformat() == move['date'])` inside `for move in account_moves`, with `corr_moves` all SIE-journal moves | the matching is O(imported moves x existing SIE moves), which is slow on large re-imports | index `corr_moves` once by `(ref, date)` in a dict. | likely |
| P-254 | Low | `l10n_tr_nilvera_einvoice` | `ce/addons/l10n_tr_nilvera_einvoice/models/account_move.py:481` | `search([('l10n_tr_nilvera_send_status','in',['waiting','sent','unknown']), ...])` with no limit | `unknown` invoices can accumulate and the cron processes them all every run | add a limit, batch it, and age out `unknown` invoices. | likely |
| P-255 | Low | `l10n_us_1099` | `ee/l10n_us_1099/wizard/generate_1099_wizard.py:56` | an unbounded `account.move.line.search` over the date range, then per positive-balance line `line.move_id.line_ids._reconciled_lines()` plus `browse(...).mapped('move_id').mapped('move_type')`, and `wizard.lines_to_export /= line` | this is N+1 queries and quadratic recordset unions on a big table, and the compute re-runs whenever the dates change | batch the reconciled-lines lookup for all positive lines at once and build the result as a single recordset or id list. | confirmed |
| P-256 | Low | `l10n_uy_edi` | `ee/l10n_uy_edi/models/account_move.py:694` | `self.search([("l10n_uy_edi_cfe_state","=","received"),("journal_id.type","=","sale")])` is unbounded, then `res[:batch_size]` | all matching rows are fetched each run and only batch_size are used | pass `limit=batch_size + 1` and trigger the cron again if the extra row exists. | likely |
| P-257 | Low | `link_tracker` | `ce/addons/link_tracker/models/link_tracker.py:101` | for each tracker in `self`, runs `self.env['link.tracker.code'].search([('link_id', 'in', tracker.ids)], limit=1, order='id DESC')` | one query per tracker on every list or form render of the non-stored `code` field | do one search or read_group for all `self.ids` and map the results by link_id. | confirmed |
| P-258 | Low | `lunch` | `ce/addons/lunch/models/lunch_order.py:75` | 3 `lunch.topping.search_count` per order (by supplier_id and topping_category) | 3 queries per order record in the compute | one `_read_group` over suppliers and categories. | likely |
| P-259 | Low | `maintenance` | `ce/addons/maintenance/models/maintenance.py:432` | per team, `search(...)` loads all open requests, then `_read_group` runs the same domain again | unbounded request counts per team, and the same query runs twice | use one `_read_group` batched over teams and derive the records from a single search. | likely |
| P-260 | Low | `marketing_automation` | `ee/marketing_automation/models/marketing_trace.py:12` | `_order = 'schedule_date DESC, id ASC'` and the cron domain `schedule_date <= now`, with `schedule_date = fields.Datetime()` unindexed | marketing.trace is a large, fast-growing table and the cron filters and sorts on an unindexed column | add `index=True` on `schedule_date` (or a partial index on state='scheduled'). | likely |
| P-261 | Low | `mass_mailing_sms` | `ce/addons/mass_mailing_sms/controllers/main.py:111` | the public route runs `mailing.subscription.search([('contact_id.phone_sanitized','=',number),('list_id','not in',...),('opt_out','=',False)])` with no limit | joins through the contact table on an unauthenticated route | limit it, or search by contact ids from a bounded domain. | likely |
| P-262 | Low | `mrp_plm` | `ee/mrp_plm/models/mrp_bom.py:136` | every BoM line create, write or unlink runs `MrpEco.sudo().search([('bom_id','=',line.bom_id.id),...])`, then per ECO a `BomChange.search(...)` plus write or create | bulk BoM-line imports pay an ECO search and rebase work per line | group the lines by bom_id and search the ECOs once per BoM. | likely |
| P-263 | Low | `payment` | `ce/addons/payment/models/payment_transaction.py:1094` | `self.search([('is_post_processed','=',False),('last_state_change','>=',retry_limit_date)])` with no limit, then `_post_process()` plus `commit()` per transaction | a backlog within the 4-day window runs in one cron run, and `last_state_change` is unindexed on a large table | add a limit with a re-trigger, and index `last_state_change`. | likely |
| P-264 | Low | `pos_blackbox_be` | `ee/pos_blackbox_be/controllers/main.py:62` | `pos_blackbox_be.log` search with `description ilike serial`, no limit | the log table grows with every session, so the report scans and renders all rows | filter on an indexed serial field and paginate or stream. | likely |
| P-265 | Low | `pos_enterprise` | `ee/pos_enterprise/models/pos_prep_order.py:39` | `search([('write_date', '<=', now - 1 day)])` then `.unlink()` | large unlink in one transaction if the cron backlog builds | batch with `limit` and `_trigger`/`_commit_progress`. | likely |
| P-266 | Low | `pos_hr` | `ce/addons/pos_hr/wizard/pos_daily_sales_reports.py:22` | `self.env['pos.order'].search([('session_id','=',self.pos_session_id.id)])` then `.mapped('employee_id')` | it loads every order of the session just to get the employees | use `_read_group` on `employee_id`. | likely |
| P-267 | Low | `pos_online_payment` | `ce/addons/pos_online_payment/models/pos_session.py:42` | `MoveLine.create(...)` for each entry of `split_receivables_online` | one create per online payment at session close | build the vals list and create in one call. | likely |
| P-268 | Low | `pos_sale` | `ce/addons/pos_sale/models/sale_order.py:70` | stored `amount_unpaid` depends on `order_line.invoice_lines.parent_state/price_total` and `pos_order_lines.refund_orderline_ids` | invoice or POS line changes trigger a deep recompute on a large sale.order table | narrow the depends, or drop the stored field. | likely |
| P-269 | Low | `pos_self_order` | `ce/addons/pos_self_order/controllers/orders.py:154` | public route builds `Domain.OR` from the client-supplied `order_access_tokens` list and calls `search(domain)` with no limit | query size is set by the caller, on an unauthenticated route | cap the number of tokens and the result size. | likely |
| P-270 | Low | `pos_self_order` | `ce/addons/pos_self_order/models/product_product.py:80` | `product._send_availability_status()` called per variant or per record after a write | mass-toggling `self_order_available` sends one bus notification per product | batch the notification. | likely |
| P-271 | Low | `pos_urban_piper` | `ee/pos_urban_piper/static/src/point_of_sale_overrirde/override/components/order_display/order_display.js:20` | `this.interval = setInterval(..., 10000)` in a component with no `clearInterval` or `onWillUnmount` | every mounted OrderDisplay leaks a 10s timer and keeps the component alive | clear the interval in `onWillUnmount`. | confirmed |
| P-272 | Low | `project_enterprise` | `ee/project_enterprise/models/project_task.py:1703` | project.task search on `planned_date_begin <= stop` and `date_deadline >= start` with no index on `planned_date_begin` | the gantt progress bar runs on every load against a large task table; the `user_ids` filter limits the rows | index the date fields. | likely |
| P-273 | Low | `project_purchase` | `ce/addons/project_purchase/models/project_project.py:142` | `search([('analytic_distribution','in',...)])` with no limit, then a Python loop with per-line `invoice_lines.filtered(lambda ...)` | the profitability panel cost grows with the number of purchase lines | use `_read_group` aggregation. | likely |
| P-274 | Low | `project_timesheet_holidays` | `ce/addons/project_timesheet_holidays/models/hr_employee.py:61` | `global_leaves._work_time_per_day()` recomputed inside the per-employee loop | repeated work-time computation on bulk employee creation | cache the result per calendar. | likely |
| P-275 | Low | `quality_control` | `ee/quality_control/models/quality.py:729`<br>`ee/quality_control/models/stock_move.py:38` | `_count_quality_checks()`/`_count_quality_points()` per product, and a `quality.point` search plus `_get_checks_values` per picking | per-record queries in a compute and in move confirmation | batch the counts and point lookups. | likely |
| P-276 | Low | `quality_control_worksheet` | `ee/quality_control_worksheet/models/quality.py:39` | `rec.env[model].search_count([('x_quality_check_id','=',rec.id)])` per record | one count per check on a dynamic worksheet model | use `_read_group` over the records. | likely |
| P-277 | Low | `quality_mrp` | `ee/quality_mrp/models/stock_move.py:33` | `_search_quality_points(...)` called up to 3 times per production order | repeated quality.point searches per MO when moves are created | search once for all products and picking types, then group the results. | likely |
| P-278 | Low | `sale_lazada` | `ee/sale_lazada/models/lazada_shop.py:1199` | `res.partner` search on `lazada_buyer_extern_id` (a Char with no index, res_partner.py:9) for each synced order | a sequential scan of the large partner table per order | add `index=True` to `lazada_buyer_extern_id`. | likely |
| P-279 | Low | `sale_planning` | `ee/sale_planning/models/planning_slot.py:390` | `search_read` on `resource_id`, `start_datetime` and `end_datetime` for planning.slot, with no index on those fields | a sequential scan of a large table for every write | index the planning.slot fields (same fix as the planning module). | likely |
| P-280 | Low | `sale_timesheet` | `ce/addons/sale_timesheet/controllers/portal.py:29` | `account.analytic.line.sudo().search(domain)` with no limit | the number of timesheets per invoice is unbounded | paginate or cap the results. | likely |
| P-281 | Low | `sale_timesheet` | `ce/addons/sale_timesheet/models/project_project.py:143` | per project, `SaleOrderLine.search(... child_of ..., limit=1)` | one query per project when the compute runs on many projects | batch the lookup by partner. | likely |
| P-282 | Low | `sign` | `ee/sign/controllers/main.py:679` | `sign.template.search([('sign_item_ids.responsible_id','in',roles.ids)])` and `sign.request.search([... 'state' in shared/sent])` with no limit | it loads every matching template and request only to test truthiness before the IAP credit check | use `limit=1` or `search_count`. | likely |
| P-283 | Low | `snailmail` | `ce/addons/snailmail/models/snailmail_letter.py:455` | unbounded search of pending and error letters, then an IAP call and `self.env.cr.commit()` per letter | the backlog grows when credit errors recur, and each run blocks on one network call per letter | add a limit and batch size with `_commit_progress`. | likely |
| P-284 | Low | `social` | `ee/social/models/social_post.py:111` | `search_count(stream_post_domain)` per post in a non-stored compute | it runs one count per post on a large table when posts are listed | use a `_read_group` over all posts, or store the count. | likely |
| P-285 | Low | `social` | `ee/social/models/social_stream_post.py:24` | `_order = 'published_date desc'` where published_date is a Datetime without an index | the feed table grows continuously and the sort has no index (stream_id is indexed) | add `index=True` to published_date. | likely |
| P-286 | Low | `social_push_notifications` | `ee/social_push_notifications/models/utm.py:22` | `self.env['social.post'].search([('utm_campaign_id','in',campaign.ids)])` inside `for campaign in self` | one search per campaign when a list or kanban is rendered | search once with `in self.ids` and group the result. | likely |
| P-287 | Low | `social_youtube` | `ee/social_youtube/models/social_stream_post.py:62` | `requests.put(...)` and `requests.delete(...)` with no timeout, while the sibling `requests.post` calls use `timeout=5` | a worker blocks if YouTube stalls | add `timeout=`. | likely |
| P-288 | Low | `spreadsheet` | `ce/addons/spreadsheet/models/res_currency_rate.py:28` | `_get_rate_for_spreadsheet` runs 2 currency searches plus a conversion for every request | the query count grows with the number of rate formulas in a sheet | cache currencies by code and batch the lookups. | likely |
| P-289 | Low | `spreadsheet_edition` | `ee/spreadsheet_edition/models/spreadsheet_mixin.py:51` | `spreadsheet._get_spreadsheet_serialized_snapshot()` runs an `ir.attachment` search for each spreadsheet without revisions | N+1 searches and a snapshot load per record over spreadsheet lists | batch the attachment search over `self.ids`. | likely |
| P-290 | Low | `stock_barcode` | `ee/stock_barcode/controllers/stock_barcode.py:213` | `stock.quant.search([('product_id','in',product_ids),('location_id.usage','=','internal')])` with no limit | a scanned product with many quants (lots and locations) returns an unbounded set on every scan | restrict by the current picking's locations or add a limit. | likely |
| P-291 | Low | `stock_barcode_mrp` | `ee/stock_barcode_mrp/models/stock_picking_type.py:12` | `mrp.production.search_count(...)` for each picking type | N+1 counts on a large transactional table when the picking-type dashboard loads (N is small) | use one `_read_group` by picking_type_id. | likely |
| P-292 | Low | `stock_picking_batch` | `ce/addons/stock_picking_batch/models/stock_picking.py:144` | `picking._find_auto_batch()` per picking, which runs batch and picking searches | this applies only when auto_batch is enabled. When it is, it adds searches per picking on confirm, assign and validate. | group the pickings by batch criteria. | likely |
| P-293 | Low | `survey_crm` | `ce/addons/survey_crm/models/survey_survey.py:26` | `for survey in self:` wraps a `_read_group([('origin_survey_id','in',self.ids)])` that already covers all of self, so it runs once per survey | N identical grouped queries per computed batch | drop the outer loop and run the group query once. | likely |
| P-294 | Low | `web` | `ce/addons/web/models/models.py:2364` | `base_line.web_read(field_spec.get('fields') or {})` is called per linked x2many line | N+1 reads in onchange on records with many linked lines | collect the base lines and call web_read once. | likely |
| P-295 | Low | `web_cohort` | `ee/web_cohort/models/models.py:79` | `self._read_group(domain=group_domain, ...)` once per row group of the first read_group | a fine interval (day) over a long period gives hundreds of queries | do a single read_group over both date_start and date_stop. | likely |
| P-296 | Low | `website_crm_partner_assign` | `ce/addons/website_crm_partner_assign/controllers/main.py:183` | `request.env['res.country.state'].sudo().search([])` and `res.country` `search([])` on every page view | loads about 5k state records per request | load the states for the selected country only, or load them lazily. | likely |
| P-297 | Low | `website_event_exhibitor` | `ce/addons/website_event_exhibitor/controllers/exhibitor.py:147` | `search(search_domain_base)` loads all other sponsors of the event and sorts them in Python on computed `is_in_opening_hours`, then keeps `[:30]` | cost grows with sponsor count per event page view | apply a limit, or sort and limit in the database. | likely |
| P-298 | Low | `website_event_track` | `ce/addons/website_event_track/controllers/event_track.py:224` | `search(base_track_domain)` loads all dated tracks of the event and builds the time slots in Python | heavy page on large events | cache the result or read only the needed fields. | likely |
| P-299 | Low | `website_forum` | `ce/addons/website_forum/controllers/website_forum.py:299` | `ForumPost.search(dom)` has no limit, `slug(forum_post.forum_id)` is called per post, and the domain includes `can_view` | sitemap regeneration reads every post | iterate in batches and use a cached sitemap with `limit`. | likely |
| P-300 | Low | `website_forum` | `ce/addons/website_forum/controllers/website_forum.py:591` | all closed posts of the forum are searched and rendered with no pagination | grows over time | paginate. | likely |
| P-301 | Low | `website_helpdesk_livechat` | `ee/website_helpdesk_livechat/models/discuss_channel.py:77` | one search per keyword with six OR'd `ilike` clauses on helpdesk.ticket | leading-wildcard scans of the ticket table, repeated per keyword | cap the number of keywords and prefer indexed or trigram fields. | likely |
| P-302 | Low | `website_hr_recruitment` | `ce/addons/website_hr_recruitment/controllers/main.py:217` | unauthenticated route runs `hr.applicant.sudo().search(...)` on `partner_name =ilike`, `partner_phone` or `linkedin_profile` with no limit | slow scans on large applicant tables, triggerable by anyone | limit the search or index the fields, and throttle the route. | likely |
| P-303 | Low | `website_slides` | `ce/addons/website_slides/controllers/main.py:139` | `request.env["mail.message"].search(PortalChatter._get_portal_message_fetch_domain(slide))` with no limit | it loads all comments on the slide on every slide page view | add a limit and paginate the comments. | likely |
| P-304 | Low | `website_slides` | `ce/addons/website_slides/controllers/main.py:1383` | `Slide.search([('channel_id','=',...),('slide_category','=','video')])` loads all videos in the channel, then `.filtered(lambda ...: slide.youtube_id == existing.youtube_id)` compares non-stored computed ids per record | it loads and computes every video in the channel on each preview request | store the video id, or search on the url or id directly. | likely |
| P-305 | Low | `website_slides` | `ce/addons/website_slides/controllers/main.py:1615` | `request.env['slide.channel'].search([])` as a fallback, when only `len(channels)==1` is used | it fetches every course record on the public profile page | use `search_count` or `limit=2`. | likely |
| P-306 | Low | `website_slides` | `ce/addons/website_slides/models/slide_channel.py:771` | `channel._action_add_members(channel.mapped('enroll_group_ids.all_user_ids.partner_id'))` | a group such as all internal users creates thousands of membership records in one inline call | batch the creation, or process it in a cron. | likely |
| P-307 | Low | `website_slides` | `ce/addons/website_slides/models/slide_channel.py:1022` | `for i, record in enumerate(browse(ids_to_resequence)): record.write({'sequence': i+1})` | this is one write per slide, with recomputes, each time a slide is added | write only the slides whose sequence changed, or use a single batched write or SQL update. | likely |
| P-308 | Low | `website_slides` | `ce/addons/website_slides/models/slide_channel_partner.py:255` | autovacuum `search([...('last_invitation_date','=',False) / ('last_invitation_date','<',limit_dt)])` with no limit, then `unlink()` | `last_invitation_date` is an unindexed Datetime, and the unbounded delete runs in a single pass on a large attendee table | add a limit and loop in batches, and index the date field. | likely |
| P-309 | Low | `whatsapp` | `ee/whatsapp/models/whatsapp_template.py:349` | `ir.actions.act_window.search(...)` per template in a non-stored compute | N+1 searches when the template list loads | do one search with `in tmpl.model_id.ids` and group the result. | likely |
| P-310 | Low | `worksheet` | `ee/worksheet/models/worksheet_template.py:33` | `self.env[record.model_id.model].search_count([])` per template | a full-table count of each custom worksheet model on every template list load | use `_read_group`, or an estimated or stored count. | likely |
| P-311 | Medium | `purchase_accountant` | `ee/purchase_accountant/models/purchase_order_line.py:36` | `_get_accrual_line_ids` runs `search_fetch(self._get_accrual_domain(), [...], order="id")` over all purchase order lines of the period with no `limit`; `split_every(5000, ...)` only batches the Python loop afterwards | It is used from a search method to build an `id in` list, so the whole set and the non-stored `*_at_date` values are computed on each search over the accrual filter. | Push the accrual condition into SQL or a stored field; bound the search. | likely |
| P-312 | Low | `quality` | `ee/quality/security/quality.xml:42` | `ir.rule` on `quality.check`: `['|', ('company_id','in',company_ids), ('point_id.company_id','in',company_ids)]` | The OR with a dotted path through `point_id` adds a join to every read of a high-volume record model and prevents a plain index scan on `company_id`. | Store `company_id` on the check (it exists) and drop the dotted branch where data allows. | likely |
| P-313 | Low | `voip_crm` | `ee/voip_crm/security/voip_crm_security.xml:6` | `ir.rule` on `voip.call`: `[("user_id.crm_team_ids", "any", [("user_id", "=", user.id)])]` | A dotted `any` sub-select through the user and its sales teams is evaluated on every read of call records by a salesperson. | Precompute the team members once per request or store the team on the call. | likely |
| P-314 | Low | `voip_hr` | `ee/voip_hr/security/voip_hr_security.xml:6` | `ir.rule` on `voip.call` combining `child_of` on the employee hierarchy, a three-level dotted path and an OR inside an `any` | The heaviest rule of the sampled set: a hierarchy walk plus a sub-select on every read of call records. | Cache the subordinate ids per request or store the manager chain. | likely |

#### 12.4.1 High-rated modules and what drives the rating

| Module | Score | Main drivers (scanner counts) | Entries |
|---|---|---|---|
| `account` | 138.5 | orm_loop interactive: 15; stored_wide_depends field: 16; orm_loop helper: 40; stored_dotted_depends field: 46 | P-07, P-08, P-09, P-10, P-51, P-52, P-158, P-159 |
| `base` | 84.1 | orm_loop interactive: 8; sql_loop helper: 23; orm_loop helper: 25; write_loop helper: 49 | P-05, P-37, P-42, P-66, P-187, P-188 |
| `stock` | 80.1 | orm_loop interactive: 10; write_loop helper: 82; orm_loop helper: 23; stored_dotted_depends field: 25 | P-01, P-50, P-76, P-77, P-78, P-160, P-161, P-162, P-163 |
| `point_of_sale` | 57.8 | orm_loop interactive: 10; orm_loop helper: 17; search_all interactive: 2; write_loop helper: 22 | P-03, P-11, P-67, P-170, P-171, P-172 |
| `mail` | 54.8 | orm_loop interactive: 4; search_nolimit interactive: 38; orm_loop helper: 15; write_loop helper: 34 | P-12, P-15, P-20, P-42, P-166, P-167, P-168, P-169 |
| `website_slides` | 54.2 | orm_loop interactive: 5; stored_wide_depends field: 9; stored_dotted_depends field: 21; search_nolimit interactive: 27 | P-73, P-156, P-303, P-304, P-305, P-306, P-307, P-308 |
| `mrp` | 53.9 | orm_loop interactive: 11; write_loop helper: 42; stored_dotted_depends field: 13; orm_loop helper: 6 | P-49, P-67, P-79, P-164, P-165 |
| `website` | 47.5 | orm_loop interactive: 4; orm_loop helper: 19; search_all interactive: 2; write_loop helper: 24 | P-14, P-16, P-17, P-28, P-65, P-70, P-82, P-182 |
| `odoo` | 40.5 | sql_loop helper: 29; flush_loop helper: 8; sleep helper: 6; commit helper: 10 | none: by design, see 12.6 |
| `web_studio` | 35.5 | orm_loop interactive: 5; orm_loop wizard: 10; write_loop interactive: 4; search_nolimit interactive: 19 | P-24, P-62, P-69, P-173 |
| `account_reports` | 30.0 | orm_loop interactive: 2; orm_loop helper: 14; sql_loop interactive: 1; search_all interactive: 1 | P-21, P-71 |
| `l10n_be_hr_payroll` | 29.1 | write_loop helper: 62; write_loop interactive: 9; orm_loop wizard: 11; orm_loop helper: 7 | see 12.6 |
| `hr_payroll` | 28.8 | orm_loop interactive: 2; stored_dotted_depends field: 15; write_loop interactive: 4; stored_wide_depends field: 2 | P-55, P-102, P-217, P-218, P-219, P-220, P-221 |
| `pos_urban_piper` | 26.8 | orm_loop interactive: 5; sudo_loop interactive: 15; search_nolimit interactive: 10; write_loop interactive: 2 | P-136, P-137, P-271 |
| `hr` | 26.3 | orm_loop interactive: 2; search_all interactive: 1; sudo_loop interactive: 9; stored_dotted_depends field: 9 | P-18, P-59, P-180 |

#### 12.4.2 Medium-rated modules

Every Medium module was hand-read (12.1). "Entries" lists the P-IDs; a module without an entry had only bounded or false-positive hits. The drivers are scanner counts, so a high score with no entry means the counted loops are bounded (12.6).

| Module | Tree | Score | Main drivers | Review | Entries |
|---|---|---|---|---|---|
| `mrp_plm` | ee | 24.9 | orm_loop interactive: 4; orm_loop helper: 9; stored_wide_depends field: 2 | hand-read: 22 (0/3/19/0) | P-262 |
| `product` | ce/addons | 24.8 | orm_loop interactive: 3; search_all interactive: 1; stored_dotted_depends field: 9 | hand-read: 19 (0/4/15/0) | P-02, P-06, P-16, P-174, P-175, P-176 |
| `hr_contract_salary` | ee | 23.5 | search_all interactive: 6; orm_loop interactive: 1; search_nolimit interactive: 18 | hand-read: 42 (0/5/34/3) | P-64 |
| `crm` | ce/addons | 21.6 | orm_loop interactive: 3; search_all interactive: 1; commit helper: 7 | hand-read: 24 (0/4/18/2) | P-04, P-81, P-181 |
| `whatsapp` | ee | 21.2 | orm_loop interactive: 5; write_loop interactive: 3; orm_loop helper: 5 | hand-read: 14 (0/1/13/0) | P-67, P-309 |
| `planning` | ee | 20.9 | orm_loop interactive: 2; orm_loop cron: 1; search_all cron: 1 | hand-read: 30 (0/7/22/1) | P-60, P-131, P-132 |
| `project` | ce/addons | 18.6 | orm_loop interactive: 1; stored_dotted_depends field: 8; write_loop helper: 12 | hand-read: 35 (0/4/26/5) | P-57, P-184, P-185, P-186 |
| `equity` | ee | 18.3 | orm_loop interactive: 5; search_nolimit interactive: 9; write_loop helper: 5 | hand-read: 14 (0/6/7/1) | P-92, P-201 |
| `timesheet_grid` | ee | 17.9 | orm_loop cron: 4; orm_loop interactive: 1; search_nolimit cron: 7 | hand-read: 16 (0/4/10/2) | P-149, P-150 |
| `web` | ce/addons | 17.9 | orm_loop interactive: 2; write_loop interactive: 10; orm_loop helper: 3 | hand-read: 11 (0/1/9/1) | P-70, P-294 |
| `l10n_ch_hr_payroll` | ee | 17.6 | write_loop helper: 39; stored_dotted_depends field: 17; orm_loop helper: 13 | hand-read: 10 (0/0/2/8) | none (bounded or false positive) |
| `website_forum` | ce/addons | 17.6 | orm_loop interactive: 2; search_all interactive: 1; search_nolimit interactive: 19 | hand-read: 31 (0/9/20/2) | P-67, P-154, P-299, P-300 |
| `account_accountant` | ee | 17.1 | orm_loop interactive: 1; flush_loop helper: 4; sql_loop helper: 2 | hand-read: 20 (1/4/6/9) | P-21, P-54, P-84 |
| `account_payment` | ce/addons | 17.0 | orm_loop interactive: 4; orm_loop wizard: 2; search_nolimit interactive: 4 | hand-read: 9 (0/0/9/0) | P-53 |
| `l10n_be_hr_payroll_dimona_auto` | ee | 16.8 | orm_loop interactive: 5; orm_loop helper: 3; write_loop helper: 6 | hand-read: 5 (0/5/0/0) | P-234 |
| `purchase` | ce/addons | 16.5 | stored_dotted_depends field: 18; orm_loop interactive: 1; write_loop helper: 5 | hand-read: 22 (0/4/18/0) | P-58, P-178, P-179 |
| `im_livechat` | ce/addons | 15.9 | search_nolimit interactive: 22; search_all interactive: 1; stored_dotted_depends field: 7 | hand-read: 35 (0/1/13/21) | P-227 |
| `gamification` | ce/addons | 15.8 | orm_loop helper: 14; search_all helper: 4; write_loop helper: 6 | hand-read: 33 (0/7/26/0) | P-94, P-205, P-206 |
| `l10n_fr_pdp` | ce/addons | 15.6 | stored_wide_depends field: 4; orm_loop interactive: 1; stored_dotted_depends field: 9 | hand-read: 21 (0/4/17/0) | P-112 |
| `data_cleaning` | ee | 15.4 | orm_loop interactive: 1; search_all cron: 3; sql_loop helper: 5 | hand-read: 24 (0/8/15/1) | P-21, P-72, P-87, P-88, P-199 |
| `hr_attendance` | ce/addons | 15.3 | orm_loop interactive: 2; sudo_loop interactive: 4; orm_loop helper: 3 | hand-read: 20 (3/8/8/1) | P-96, P-97, P-209, P-210 |
| `l10n_mx_edi` | ee | 15.2 | orm_loop interactive: 2; commit helper: 15; stored_dotted_depends field: 7 | hand-read: 26 (0/1/24/1) | P-248 |
| `social` | ee | 15.0 | orm_loop interactive: 2; search_all interactive: 2; write_loop helper: 5 | hand-read: 11 (0/2/6/3) | P-284, P-285 |
| `l10n_it_edi` | ce/addons | 14.6 | orm_loop interactive: 2; search_all interactive: 1; orm_loop cron: 1 | hand-read: 11 (0/4/7/0) | P-242, P-243 |
| `hr_holidays` | ce/addons | 14.5 | stored_wide_depends field: 2; orm_loop helper: 3; sudo_loop interactive: 3 | hand-read: 27 (0/10/6/11) | P-99, P-100, P-101, P-216 |
| `survey` | ce/addons | 13.9 | orm_loop interactive: 2; stored_dotted_depends field: 6; search_nolimit interactive: 8 | hand-read: 18 (0/1/12/5) | P-148 |
| `l10n_au_hr_payroll_account` | ee | 13.7 | orm_loop interactive: 2; orm_loop helper: 4; orm_loop wizard: 3 | hand-read: 16 (0/5/8/3) | P-229, P-230, P-231 |
| `website_sale` | ce/addons | 13.5 | orm_loop interactive: 1; search_all helper: 4; sudo_loop interactive: 5 | hand-read: 21 (0/4/17/0) | P-83, P-183 |
| `mass_mailing` | ce/addons | 13.4 | orm_loop interactive: 1; search_all interactive: 1; orm_loop helper: 4 | hand-read: 23 (0/4/15/4) | P-126, P-127 |
| `account_peppol` | ce/addons | 13.3 | orm_loop interactive: 2; commit helper: 9; orm_loop helper: 3 | hand-read: 19 (0/0/18/1) | none (bounded or false positive) |
| `html_editor` | ce/addons | 13.2 | orm_loop interactive: 1; write_loop interactive: 1; search_nolimit interactive: 3 | hand-read: 6 (0/3/2/1) | P-29, P-104 |
| `l10n_ke_edi_oscu_stock` | ee | 13.1 | orm_loop interactive: 2; orm_loop helper: 8; orm_loop cron: 1 | hand-read: 10 (0/3/7/0) | P-117, P-118 |
| `esg_csrd` | ee | 13.1 | orm_loop interactive: 3; search_nolimit interactive: 5; write_loop helper: 4 | hand-read: 12 (0/2/9/1) | P-93, P-203 |
| `lunch` | ce/addons | 13.0 | orm_loop interactive: 3; flush_loop helper: 1; sql_fmt helper: 1 | hand-read: 13 (0/7/5/1) | P-123, P-124, P-258 |
| `iot` | ee | 12.8 | orm_loop interactive: 2; sleep helper: 5; write_loop interactive: 4 | hand-read: 13 (0/0/13/0) | none (bounded or false positive) |
| `sign` | ee | 12.7 | write_loop helper: 16; stored_dotted_depends field: 8; search_nolimit interactive: 7 | hand-read: 20 (0/2/14/4) | P-26, P-282 |
| `web_unsplash` | ce/addons | 12.3 | sudo_loop interactive: 1 | hand-read: 4 (0/3/1/0) | P-27 |
| `sale` | ce/addons | 11.8 | orm_loop interactive: 1; stored_dotted_depends field: 7; orm_loop helper: 2 | hand-read: 15 (0/3/11/1) | P-56, P-80, P-177 |
| `event` | ce/addons | 11.4 | orm_loop interactive: 1; flush_loop helper: 3; orm_loop helper: 4 | hand-read: 16 (0/1/11/4) | P-204 |
| `pos_enterprise` | ee | 11.4 | orm_loop interactive: 2; search_all interactive: 1; search_all helper: 2 | hand-read: 10 (3/2/4/1) | P-74, P-133, P-265 |
| `account_online_synchronization` | ee | 11.2 | orm_loop interactive: 1; commit helper: 8; orm_loop helper: 2 | hand-read: 17 (0/1/12/4) | P-192 |
| `sale_subscription` | ee | 11.2 | search_all interactive: 1; stored_dotted_depends field: 5; write_loop helper: 8 | hand-read: 17 (2/2/11/2) | P-75, P-142, P-143 |
| `l10n_ar` | ce/addons | 11.1 | orm_loop interactive: 3; search_all interactive: 1 | hand-read: 5 (0/0/5/0) | none (bounded or false positive) |
| `l10n_be_hr_payroll_fleet` | ee | 10.9 | orm_loop interactive: 3; stored_dotted_depends field: 5; sudo_loop interactive: 2 | hand-read: 4 (0/1/2/1) | P-235 |
| `sales_team` | ce/addons | 10.8 | search_all interactive: 3; orm_loop interactive: 1; search_nolimit interactive: 3 | hand-read: 7 (0/0/7/0) | none (bounded or false positive) |
| `stock_barcode` | ee | 10.7 | orm_loop interactive: 2; search_all helper: 4; search_nolimit interactive: 8 | hand-read: 8 (0/1/7/0) | P-290 |
| `l10n_in_reports` | ee | 10.6 | orm_loop helper: 10; write_loop helper: 11; commit cron: 2 | hand-read: 13 (0/2/11/0) | P-241 |
| `helpdesk_stock` | ee | 10.4 | orm_loop interactive: 3; orm_loop wizard: 3; search_nolimit interactive: 2 | hand-read: 4 (0/3/0/1) | P-61 |
| `pos_blackbox_be` | ee | 10.3 | orm_loop interactive: 1; write_loop interactive: 3; orm_loop helper: 5 | hand-read: 5 (0/1/3/1) | P-264 |
| `l10n_hk_hr_payroll` | ee | 10.2 | orm_loop interactive: 2; stored_dotted_depends field: 4; orm_loop helper: 3 | hand-read: 9 (1/2/5/1) | P-114, P-115 |
| `l10n_in_hr_payroll` | ee | 10.2 | write_loop interactive: 6; stored_wide_depends field: 2; orm_loop wizard: 5 | hand-read: 9 (0/2/4/3) | P-240 |
| `website_crm_partner_assign` | ce/addons | 10.0 | search_all interactive: 3; orm_loop helper: 4; write_loop helper: 8 | hand-read: 10 (0/5/4/1) | P-152, P-296 |
| `loyalty` | ce/addons | 9.7 | orm_loop interactive: 2; stored_wide_depends field: 1; write_loop helper: 6 | hand-read: 8 (0/2/4/2) | P-122 |
| `l10n_us_hr_payroll` | ee | 9.5 | orm_loop interactive: 3; search_nolimit interactive: 3; stored_dotted_depends field: 1 | hand-read: 3 (0/0/3/0) | none (bounded or false positive) |
| `helpdesk` | ee | 9.4 | stored_dotted_depends field: 7; orm_loop helper: 4; sql_fmt helper: 2 | hand-read: 12 (0/3/7/2) | P-95, P-207 |
| `appointment` | ee | 9.4 | orm_loop interactive: 1; search_nolimit interactive: 11; stored_dotted_depends field: 4 | hand-read: 19 (0/2/9/8) | P-194, P-195 |
| `sale_timesheet` | ce/addons | 9.3 | orm_loop interactive: 2; stored_dotted_depends field: 5; sudo_loop interactive: 3 | hand-read: 6 (0/3/1/2) | P-144, P-280, P-281 |
| `l10n_cl_edi` | ee | 9.0 | orm_loop interactive: 1; orm_loop helper: 9; commit helper: 4 | hand-read: 11 (0/5/6/0) | P-109, P-110, P-238 |
| `sale_stock_renting` | ee | 8.9 | orm_loop interactive: 2; write_loop helper: 5; search_all helper: 1 | hand-read: 8 (0/2/5/1) | P-141 |
| `analytic` | ce/addons | 8.8 | orm_loop interactive: 2; orm_loop helper: 3; stored_dotted_depends field: 1 | hand-read: 8 (0/0/7/1) | none (bounded or false positive) |
| `hr_referral` | ee | 8.8 | orm_loop interactive: 2; search_all helper: 3; sql_fmt helper: 2 | hand-read: 6 (0/1/3/2) | P-224 |
| `hr_expense` | ce/addons | 8.8 | orm_loop interactive: 1; stored_dotted_depends field: 5; stored_wide_depends field: 1 | hand-read: 8 (0/4/3/1) | P-211, P-212, P-213 |
| `account_asset` | ee | 8.6 | orm_loop interactive: 1; write_loop helper: 12; stored_dotted_depends field: 4 | hand-read: 9 (0/0/7/2) | none (bounded or false positive) |
| `calendar` | ce/addons | 8.4 | search_nolimit interactive: 10; stored_wide_depends field: 1; write_loop interactive: 2 | hand-read: 18 (0/0/16/2) | none (bounded or false positive) |
| `l10n_gr_edi` | ce/addons | 8.2 | orm_loop cron: 3; stored_dotted_depends field: 3; commit helper: 2 | hand-read: 7 (0/3/4/0) | P-113 |
| `quality_control` | ee | 8.1 | orm_loop interactive: 2; orm_loop helper: 5; stored_dotted_depends field: 1 | hand-read: 4 (0/4/0/0) | P-140, P-275 |
| `l10n_my_edi` | ce/addons | 8.0 | search_all interactive: 1; commit helper: 6; sleep helper: 3 | hand-read: 15 (0/7/8/0) | P-19, P-43, P-251, P-252 |
| `sale_shopee` | ee | 8.0 | orm_loop interactive: 1; commit helper: 3; orm_loop helper: 3 | hand-read: 8 (1/0/7/0) | P-41 |

#### 12.4.3 Priority modules named in the previous plan

| Module | Rating | Review | Findings |
|---|---|---|---|
| `account` | High | hand-read: 146 (0/3/107/36) | P-07, P-08, P-09, P-10, P-51, P-52, P-158, P-159 |
| `stock` | High | hand-read: 84 (0/18/55/11) | P-01, P-50, P-76, P-77, P-78, P-160, P-161, P-162, P-163 |
| `mrp` | High | hand-read: 33 (0/3/26/4) | P-49, P-67, P-79, P-164, P-165 |
| `mail` | High | hand-read: 101 (0/5/55/41) | P-12, P-15, P-20, P-42, P-166, P-167, P-168, P-169 |
| `point_of_sale` | High | hand-read: 46 (0/5/41/0) | P-03, P-11, P-67, P-170, P-171, P-172 |
| `web_studio` | High | hand-read: 45 (0/1/41/3) | P-24, P-62, P-69, P-173 |
| `l10n_be_hr_payroll` | High | hand-read: 36 (0/0/19/17) | none (bounded or false positive) |
| `product` | Medium | hand-read: 19 (0/4/15/0) | P-02, P-06, P-16, P-174, P-175, P-176 |
| `sale` | Medium | hand-read: 15 (0/3/11/1) | P-56, P-80, P-177 |
| `purchase` | Medium | hand-read: 22 (0/4/18/0) | P-58, P-178, P-179 |
| `hr` | High | hand-read: 35 (5/3/23/4) | P-18, P-59, P-180 |
| `crm` | Medium | hand-read: 24 (0/4/18/2) | P-04, P-81, P-181 |
| `website` | High | hand-read: 46 (0/4/40/2) | P-14, P-16, P-17, P-28, P-65, P-70, P-82, P-182 |
| `website_sale` | Medium | hand-read: 21 (0/4/17/0) | P-83, P-183 |
| `project` | Medium | hand-read: 35 (0/4/26/5) | P-57, P-184, P-185, P-186 |
| `base` | High | hand-read: 122 (0/7/53/62) | P-05, P-37, P-42, P-66, P-187, P-188 |
| `hr_payroll` | High | hand-read: 38 (2/9/23/4) | P-55, P-102, P-217, P-218, P-219, P-220, P-221 |
| `documents` | Low | hand-read (top hits): 13 (0/4/5/4) | P-22, P-89, P-90, P-200 |
| `spreadsheet` | Low | hand-read (top hits): 1 (0/1/0/0) | P-288 |
| `spreadsheet_dashboard` | Low | hand-read (top hits): 1 (0/0/1/0) | none (bounded or false positive) |
| `spreadsheet_edition` | Low | hand-read (top hits): 2 (0/1/1/0) | P-289 |
| `hr_payroll_account` | Low | hand-read (top hits): 1 (0/0/1/0) | none (bounded or false positive) |

Families named in the plan: `l10n_*`: 1 High, 16 Medium, 160 Low, 393 Clean; `hr_payroll*`: 1 High, 4 Low, 4 Clean; `documents*`: 11 Low, 11 Clean; `spreadsheet*`: 7 Low, 23 Clean. Per-module detail is in 12.3.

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

**11. Cron method with an unbounded `search`**

* Hits (pass 2): 186 in 101 modules. Largest: `l10n_in_reports` 8, `timesheet_grid` 7, `hr_attendance` 5, `l10n_ke_edi_oscu` 4, `l10n_fr_pdp` 4, `l10n_dk_nemhandel` 4.
* Why: The cron loads every candidate row into memory and, usually, processes each in the same transaction. With one cron thread a backlog delays every other cron, and a failure late in the run rolls back or repeats the work.
* Shared fix: Add `limit=` (batch size), process in batches with a commit between batches, and re-trigger the cron while work remains (`_trigger`).
* Examples: P-75, P-82, P-83, P-85, P-86, P-95.

**12. Loop that calls a helper which itself searches**

* Hits (pass 2): 673 in 136 modules. Largest: `account` 63, `base` 50, `stock` 40, `mail` 39, `account_reports` 22, `odoo` 18.
* Why: The scan sees no ORM call in the loop body, but the callee runs an unbounded `search`/`read_group` per iteration. Hidden N+1.
* Shared fix: Make the helper accept a recordset, or compute the lookup once before the loop.
* Examples: P-64, P-99, P-106, P-165, P-195, P-243.

**13. Stored compute whose `@api.depends` starts with a one2many/many2many**

* Hits (pass 2): 201 in 66 modules. Largest: `account` 22, `website_slides` 20, `stock` 11, `purchase` 10, `mrp` 9, `hr_payroll` 9.
* Why: A write on any line, or adding a line, marks the parent for recompute; on wide parents (orders, moves, channels) one edit fans out to all dependent stored fields.
* Shared fix: Keep stored aggregates narrow; update counters with `_read_group` in the compute or an SQL increment.
* Examples: P-73, P-98, P-112, P-121, P-122, P-126.

**14. Unindexed field in `_order` or in a search domain**

* Hits (pass 2): 194 in 98 modules. Largest: `base` 17, `fleet` 9, `hr_holidays` 7, `purchase` 6, `project` 5, `mail` 5.
* Why: Default list ordering and frequent filters on a large table sort or scan without an index. Odoo does not index many2one, char or date columns unless `index=` is set.
* Shared fix: Add `index=True` / `index="btree_not_null"` through an override on the field you filter or order on; check with `EXPLAIN` on real data first.
* Examples: P-80, P-101, P-123, P-132, P-136, P-138.

**15. `@route` with `search` / `search_read` and no `limit`**

* Hits (pass 2): 429 in 120 modules. Largest: `mail` 32, `hr_contract_salary` 24, `im_livechat` 22, `website_slides` 19, `website_forum` 19, `web_studio` 18.
* Why: A public or portal route that loads an unbounded set. Most hits are bounded by the domain (a record id, the current user) and are counted only; the ones read by hand and kept are in 12.4.
* Shared fix: Paginate and cap `limit` server side; never trust a client-supplied limit.
* Examples: P-63, P-64, P-78, P-90, P-182, P-183.

**16. Leading-wildcard `like` and `ilike`**

* Hits (pass 2): 3 in 2 modules. Largest: `web_studio` 2, `l10n_din5008` 1.
* Why: A btree index cannot serve `%x` or `%x%`; on a large table it is a sequential scan.
* Shared fix: Use `pg_trgm` indexes (`index="trigram"`) on searched fields, or search on a prefix.
* Examples: P-104, P-144, P-242, P-264, P-301, P-302.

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


**Bounded-loop cases found in the hand review (this round).** The reviewers marked **2,085** hits as real patterns with a small, bounded N. They are not defects and are not in 12.4. By the reason given:

| Reason | Hits | Examples (path:line, reviewer note) |
|---|---|---|
| companies, websites, journals, warehouses, configuration or other small tables | 973 | `ce/addons/account/models/account_tax.py:317` loop over (country,company) groups, tax group is small config table, limit=1<br>`ce/addons/account/models/partner.py:89` fiscal positions are small config; limit=1<br>`ce/addons/account/models/account_bank_statement_line.py:193` loop over journals in recordset (few); SQL per journal is intentional |
| other bounded or unresolved caller (reviewer judgement) | 648 | `ce/addons/account/models/account_document_import_mixin.py:51` intentional commit in attachment import, guarded by _can_commit<br>`ce/addons/account/models/sequence_mixin.py:413` retry loop on unique violation for sequence, rare<br>`ce/addons/account/models/account_account_tag.py:126` loop over installed languages, data-load helper |
| wizard, single record, form view only or admin/developer screen | 198 | `ce/addons/account/models/account_account.py:572` related_taxes_amount only shown on account form view<br>`ce/addons/account/models/account_payment.py:638` limit=1 on accounts, only when no partner; payment form compute<br>`ce/addons/account/models/account_move.py:4540` onchange on one record; limit=1 |
| a `limit`, a record id or a narrow domain bounds the set | 145 | `ce/addons/account/models/account_tax.py:5236` tax fuzzy search with narrow domain; import path<br>`ce/addons/account/models/account_account.py:1083` write of account currency rare; account_id indexed (account_id,date idx)<br>`ce/addons/account/models/account_bank_statement_line.py:519` per-line search limit=1 on res.partner.bank; reconcile path |
| loop over a bounded structure (fixed dict, fields of one model, chunk or batch) | 121 | `ce/addons/account/models/account_bank_statement_line.py:108` stored compute on statement line, standard recompute batching<br>`ce/addons/account/models/account_move.py:551` inherent stored amount computes on account.move; per-move recompute, batched by ORM<br>`ce/addons/account/models/account_document_import_mixin.py:159` per imported attachment group write; upload batch size |

* `stock/models/stock_move.py:545` (`_compute_forecast_information`): a reviewer flagged the `read()` there as Medium. It runs once per distinct (warehouse, date) key and not per move, as noted above, so it stays here.
* `ai_crm_livechat/models/ai_agent.py:18`: found while sampling a Clean module: `self.created_leads_count = ...` assigns to `self` inside a loop over agents instead of the loop variable. This is a correctness defect on multi-record recordsets, not a performance one, so it has no P-ID.
* Hits where a reviewer said "false positive" (563) are mainly: a search by id, token or unique key; a wizard on one record; a `limit` that the scanner did not see; an index flag on a field of an SQL view (`_auto = False`) where an index does not apply; and a write that is already chunked.

### 12.7 Verification of this section

**Totals of this round.**

* Hits read by reviewers: **3,099** in **511** modules (High and Medium: 83 modules; Low: 428 of 528). Reviewer verdicts: 29 confirmed, 422 likely, 2,085 bounded, 563 false positive. A "likely" verdict becomes a row in 12.4 only after merging hits of the same function and removing the ones already listed.
* New findings: **241** (P-74 to P-314): High 2, Medium 83, Low 156; status confirmed 14, likely 227. Of the rows, 4 come from the Clean sample.
* Reviewers also re-found, independently, about 40 sites that already had an ID (for example `hr_version.py:570` and `hr_employee.py:537` = P-18, `crm_lead.py:665` = P-04, `account_move.py:1517` = P-07, `stock_orderpoint.py:113,267` = P-50, `planning_slot.py:449` = P-60, and the no-timeout sites of section 11). Those were not given new IDs.
* **Second reading of P-49 to P-73.** No finding was disproved, so none is withdrawn. For P-49 (form-only counts), P-51, P-52, P-53, P-56, P-57, P-62, P-64, P-65, P-66, P-67, P-68, P-69, P-71 and P-73 a reviewer judged the N small or the field form-only; those are scale judgements about the same code, and the severities were left as they were. P-61 was matched by a reviewer on a different pattern at that line and is unchanged.
* **What I opened myself.** Of the 111 Medium and High candidates the reviewers reported, I opened the cited function (or the helper it calls) for 36: both High ones, every row a reviewer marked confirmed, the ones whose cited line is only a call to a helper, and 11 drawn at random. Of the 11 random ones, 5 held as stated, 2 were downgraded to Low (`website/models/website.py:1670` and `website_forum/controllers/website_forum.py:299` iterate a sitemap generator by design) and 4 duplicated an existing ID. For the rest I re-opened the cited line only; those rows are marked likely. All 241 rows were checked by script for the cited line (below).
* **Opened and downgraded or dropped:** `stock/models/stock_move.py:545` (moved to 12.6); `stock/models/product_strategy.py:153`, `l10n_se_sie_import/wizard/import_wizard.py:624`, `l10n_us_1099/wizard/generate_1099_wizard.py:56` (wizard, one record) and the `setInterval` in `pos_urban_piper/static/src/point_of_sale_overrirde/override/components/order_display/order_display.js:20` (10 s timer, one per component) were set to Low. About 40 candidates duplicated an existing ID and were dropped.
* **P-49 to P-73 (last round):** their functions were opened last round (12.7 of the previous revision); this round only re-read by reviewers (second reading, above).

**Clean sample.** 127 of 792 Clean modules were read (92 with a controller, a cron or an `ir.rule`; 35 drawn at random with seed 2153 from the 700 others, 5%). The reader looked at controllers, cron methods called from XML, `ir.rule` domains and models with `grep` for the patterns above and by reading the flagged spots; it did not read every file line by line. Result: 4 performance rows (P-311, P-312, P-313, P-314) in 4 modules (`purchase_accountant`, `quality`, `voip_crm`, `voip_hr`) and one correctness bug (above). So **a scanner rating of Clean means no pattern of the pass-1 and pass-2 checks, not that the module is free of issues**: `ir.rule` and XML are not covered by the AST scan and the sample found three rule problems there.

**Registry pass (read-only, installed modules only).** the Odoo shell (`odoo shell --no-http`) with a read-only script: no write, no module change, no restart. The database has 20 installed modules and 75 stored models, so this covers a small part of the 1,464 directories; every other module is covered by the AST check only (source "AST"). Results (source "registry"):

| Check | Source | Result |
|---|---|---|
| stored many2one without `index` (all models, `create_uid`/`write_uid` included) | registry | `base` 53, `html_editor` 1, `iap` 1, `web` 1 |
| `_order` on a non-stored or unindexed char/date/many2one field | registry | 34 entries, all on small `ir.*` / `res.*` tables (for example `res.users.login`, `res.partner.category.name`, `ir.model.data` name/model/module); `res.users` orders on the non-stored `name`, which Odoo overrides in SQL (12.6) |
| `ir.rule` domains with a dotted path or `child_of`/`parent_of` | registry | 5 rules: `web` `res.users.settings.embedded.action`; `base` `res.partner.bank`; `base` `res.partner`; `base` `res.partner`; `base` `res.currency.rate`. The `res.partner` and `res.currency.rate` rules use `child_of` on companies (few rows, by design). |
| unindexed `Many2one`/`Date` fields in `_order` or domains, non-installed modules | AST | 194 / 389 hits, counted per module in 12.3 |
| `ir.rule` with sub-selects, non-installed modules | text read | only for the Clean sample (P-312 to P-314); not scanned for other modules |

* **Coverage (this round):** a script compares the module names in the four 12.3 tables with `ls` of each tree: table 1: 1 rows, 1 directories, match True; table 2: 24 rows, 24 directories, match True; table 3: 646 rows, 646 directories, match True; table 4: 793 rows, 793 directories, match True. Expected 1 / 24 / 646 / 793: yes.
* **Not scanned:** 61 rows (60 `test_*` and 1 `iot_drivers`), same as before: yes.
* **Totals (this round):** a script sums every category column of the 12.3 rows and compares it with the section 2 raw-count table: 34 of 34 category rows match. Per-category sums: ORM loop 1,014, helper loops 673, `search([])` 256, SQL loop 93, unindexed `_order` 194, unindexed domain 389, stored x2many depends 201, cron unbounded 186, no-timeout 34. The pass-2 `_order` on non-stored compute column sums to 3 (pass 1: 2).
* **Section 11.1 recount:** `ext.py` was re-run unchanged and gave the same output as last round (customer-repository paths filtered out); call sites in the table 396, sites in the filtered JSON 396: match.
* **Cited lines (all, old and new):** a script re-read every `path:line` in the report: 389 distinct citations, 389 resolve to a non-blank line, 0 past the end of the file or blank, 0 that name a file by a path the script cannot resolve (shortened names such as `models/x.py`, checked by hand). For the 266 structured findings it also checked that the first cited line (+/-2 lines) holds the quoted token: 0 mismatches.
* **Leakage (this round):** grep of the report for the names of the customer addons, the database name, tool names of the host platform, personal names, e-mail addresses and IP addresses: 0 customer or instance names ([]), 0 e-mail-like strings ([]), 0 IPv4 strings. The 12.7 registry pass names only standard Odoo modules.
* **References:** every `section N` and `12.x` reference was matched to a heading: 12 references, 0 without a heading ([]).
* **Repository:** `git diff --stat` shows only `docs/PERFORMANCE_REPORT.md` ( 1 file changed, 1993 insertions(+), 1565 deletions(-)). Scanner scripts and output stay in `/tmp`. No code outside this file was changed.
* **Instance:** the registry pass was read-only (no write, no module change). No Odoo restart, module install or upgrade was needed or run for this change.

