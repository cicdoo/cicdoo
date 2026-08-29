# SQL Dashboard Builder

Drag-and-drop SQL report and multi-dashboard builder with sharable snapshots.

## Models

- **`sql.report.query`** (`models/sql_report_query.py`) — a single report definition.
  Either built visually (rows/columns/measures/filters over any model, pivot-style)
  or, for the "SQL Report Manager" group, a raw read-only SQL `SELECT`. Owns
  `sql.report.query.column` (`models/sql_report_query_column.py`), the column
  metadata (key/label/type) used to shape query results for widgets.
- **`sql.dashboard.dashboard`** (`models/sql_dashboard.py`) — a named dashboard with a
  1-4 column layout (`column_count`) and `group_ids` visibility scoping. Has many
  `sql.dashboard.widget` and `sql.dashboard.share`.
- **`sql.dashboard.widget`** (`models/sql_dashboard_widget.py`) — one widget on a
  dashboard: a `query_id`, a `widget_type`, a grid position (`column_index`,
  `sequence`), a `size` (s/m/l/full), and a `config` JSON blob (x-axis field,
  measures, KPI format) used to shape the query's raw rows into what the
  renderer for that `widget_type` expects.
- **`sql.dashboard.share`** (`models/sql_dashboard_share.py`) — a public, token-protected
  link to one dashboard, with a frozen `snapshot_data` JSON blob and optional
  `expires_at`.

## Security model

Two groups (`security/security.xml`):
- `group_sql_report_user` ("SQL Report User") — build/use the visual query builder,
  build dashboards and widgets from queries they can access.
- `group_sql_report_manager` ("SQL Report Manager", implies User) — additionally
  allowed to write raw SQL `SELECT` queries.

`ir.rule`s (`security/ir_rule.xml`) scope `sql.report.query`, `sql.dashboard.dashboard`,
`sql.dashboard.widget` and `sql.dashboard.share` by the record's (or its dashboard's)
`group_ids`: visible if `group_ids` is empty (open to any SQL Report user) or the
current user belongs to one of the listed groups. Managers see everything.

Raw SQL is validated in `sql_report_query.py` (`~lines 15-21, 106-177`) before
execution: single-statement enforcement, a forbidden-keyword blocklist (DDL/DML
keywords), and an `EXPLAIN`-only dry run to catch errors without touching data.

Two `ir.config_parameter` safety knobs (`data/ir_config_parameter_data.xml`):
- `sql_dashboard_builder.max_rows` (default `10000`) — hard cap on rows a query
  can return.
- `sql_dashboard_builder.statement_timeout_ms` (default `10000`) — Postgres
  `statement_timeout` applied while executing a report query.

## Widget types

`table`, `kpi`, and the full Chart.js v4 built-in chart-type catalog: `bar`, `line`,
`pie`, `doughnut`, `radar`, `polarArea`, `bubble`, `scatter`. Horizontal bars and
filled/smoothed lines are config toggles on `bar`/`line` rather than separate types.

To add a new widget/chart type:
1. Add the new value to the `widget_type` `Selection` in `models/sql_dashboard_widget.py`.
2. Add a render branch for it in `static/src/dashboard/widget_renderer.js` (and
   `widget_renderer.xml` if it needs new markup).
3. If it needs configuration (extra measures, axis fields, etc.), extend
   `static/src/dashboard/add_widget_dialog.js` and `.xml` so the picker exposes it.

The same renderer is reused, read-only, on the public snapshot page
(`static/src/public_dashboard/`), so a new chart type is automatically available
there once it renders from `widget.data` the same way.

## Sharing

Creating a `sql.dashboard.share` immediately snapshots the dashboard: `create()`
calls `action_refresh_snapshot()`, which walks the dashboard's widgets (as the
share's creator, so the snapshot reflects what that user can see) and stores the
rendered output as JSON on `snapshot_data`. A failing widget query is caught and
recorded as `{'error': ...}` in its own slot rather than failing the whole share.

The public URL (`full_url`, e.g. `<base_url>/sql_dashboard/share/<id>/<token>`) is
served by `controllers/main.py`, which checks the token with a constant-time
comparison, an `active` flag, and an optional `expires_at`, then returns
`snapshot_data` as-is. **The snapshot is frozen by design** — a public link never
re-executes live SQL for anonymous visitors. To publish fresh data, open the share
record and click **Refresh Snapshot** (or call `action_refresh_snapshot()`), or
recreate the share from the dashboard's **Share** button in the toolbar.
