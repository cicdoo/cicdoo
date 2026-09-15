# s3_filestore — feature reference for future backports

This document describes what the module does in version-agnostic terms, for
use when backporting it to other Odoo branches (13.0-17.0 and beyond). It
intentionally avoids naming specific hook signatures as guaranteed — check
the target branch's `ir_attachment.py` first (see "Version-dependent
exceptions" below).

## Purpose

A pluggable `ir.attachment` storage backend (`'s3'`) that sits alongside
core's built-in `'file'` and `'db'` backends. It works with Amazon S3 or any
S3-compatible object store (Cloudflare R2, MinIO, etc.) via a configurable
endpoint URL. The active backend is selected through the same
`ir_attachment.location` system parameter core already uses to switch
between `file` and `db` — this module doesn't invent a new selector.

## Configuration surface

All configuration is plain `ir.config_parameter` values, exposed through a
`res.config.settings` extension:

- `s3_filestore.bucket_name` — required.
- `s3_filestore.region`, `s3_filestore.endpoint_url` — optional; endpoint
  override is what makes non-AWS S3-compatible stores work.
- `s3_filestore.key_prefix` — optional path prefix inside the bucket (e.g.
  `prod/`), useful for sharing one bucket across environments.
- `s3_filestore.access_key_id`, `s3_filestore.secret_access_key` — static
  credentials; falls back to boto3's default credential chain (IAM role,
  env vars, etc.) when unset.
- `s3_filestore.sync_concurrency` — how many attachments are migrated in
  parallel per cron run (bounded ceiling; see "Background sync" below).
- `s3_filestore.cors_allowed_origins` — optional comma-separated override;
  defaults to `web.base.url` if unset. Needed because attachment reads are
  served via presigned URLs the browser fetches directly from the bucket
  (cross-origin from Odoo's own domain).

## Storage contract

Implements the backend seam core exposes for alternate attachment storage.
On the branches this was developed against, that seam is:

- `_storage()` — returns `'s3'` (or falls back to `'file'`; see
  "Neutralized-database behavior").
- `_get_path()` / `_file_write()` — write new content, return the stored
  filename (`store_fname`) that later reads use to find it again. This
  module prefixes S3-backed filenames with a `s3://` marker so `_file_read`/
  `_file_delete`/`_to_http_stream` can recognize which records live on S3
  vs. local disk vs. inline DB storage, all three of which can coexist in
  the same database.
- `_file_read()` — read content back by stored filename.
- `_file_delete()` — called when an attachment's content becomes
  unreferenced; deletes the remote object once the local refcount (other
  `ir_attachment` rows sharing the same `store_fname`, since content is
  deduplicated by checksum) hits zero.
- `_to_http_stream()` — how content is served over HTTP; this module
  redirects to a short-lived presigned S3 URL rather than proxying bytes
  through Odoo, except for CSS/JS asset bundles (which contain
  root-relative `url()` references that break if served from a different
  origin — those are streamed through Odoo instead).
- `_gc_file_store()` (autovacuum) — periodic garbage collection hook; only
  relevant for local-disk storage, so this module's override is a no-op
  passthrough when the current backend is S3.

## Background sync

Content doesn't move between backends synchronously on `_storage()` change
— an admin flips `ir_attachment.location`, and two directions of background
migration pick up the difference:

- **To S3**: attachments not yet on S3 (a "pending" domain: binary type,
  local content, not already S3-marked) get uploaded and their
  `store_fname` rewritten to the S3-marked form.
- **Back to local**: attachments still S3-marked once the backend has been
  switched away from S3 get downloaded and rewritten to local storage.

Both directions are driven by their own `ir.cron` jobs, batched (bounded
`search(..., limit=batch_size)` per iteration) and resumable — if a run
can't finish in one pass, it self-reschedules via `_trigger()` rather than
looping forever in a single cron invocation. The reschedule threshold is a
time/CPU budget derived from the cron time/CPU limits configured for the
Odoo process (`limit_time_real_cron`, `limit_time_cpu`), so the sync loop
yields back to the cron watchdog before it kills the worker mid-batch.

A third `ir.cron` job periodically recomputes dashboard statistics (total /
synced / pending counts) into cached `ir.config_parameter` values, so the
live dashboard only ever reads a cache rather than scanning the attachment
table on every poll.

Per-slot progress (which attachment id/name/size each concurrent worker is
currently handling) is written to `ir.config_parameter` during a sync run
and cleared when the run ends, so a live dashboard can poll and show
"N thread(s) syncing now" without needing a push channel.

## Neutralized-database behavior

**This is a CICDoo/staging-platform concept (a `database.is_neutralized`
system parameter), not stock Odoo** — most target branches for a backport
won't need it unless they run on the same platform. Where it exists, its
contract is:

- Forces `_storage()` to `'file'` so a neutralized copy of a production
  database never talks to the real S3 bucket.
- Blocks new S3 reads, writes, CORS configuration, and sync attempts with a
  clear `UserError`, so a developer poking at a neutralized staging copy
  gets a readable error instead of a silent wrong-bucket write or a
  confusing credentials failure.
- **Must not** block deleting the local `ir_attachment` row that happens to
  still point at an S3 key — that deletion has to silently skip the remote
  object instead of raising. Get this wrong and every attachment
  `unlink()` (and the GC autovacuum, which deletes in bulk) on a
  neutralized database starts throwing, because neutralized databases are
  never actually short of attachments pointing at S3 content from before
  neutralization. This is the single highest-value behavioral detail to
  preserve exactly when backporting: it is easy to "simplify" by making the
  neutralized check uniform across all S3 operations, and that simplification
  breaks basic attachment deletion.

## `post_init_hook` packaging pitfall

Odoo's module loader resolves a manifest's `'post_init_hook'` string via
`getattr()` on the *module package's own `__init__` object* — not by
importing the submodule that defines it. Concretely: `__init__.py` must do

```python
from .hooks import post_init_hook
```

so that `post_init_hook` is a direct attribute of the package. Writing

```python
from . import hooks
```

instead leaves `hooks` importable but `post_init_hook` absent from the
package namespace, and a fresh install raises `AttributeError` at the very
last step of installing the module. This is a one-line, easy-to-miss
regression — verify it explicitly (a `hasattr(package, 'post_init_hook')`
check) in any backport's test suite rather than trusting a read-through of
the diff.

## Known edge cases to re-verify per target version

- **Connection-pool sizing**: if the sync implementation opens a dedicated
  DB connection per concurrent worker (rather than sharing one cursor
  serially), the configured concurrency ceiling must leave headroom under
  the target instance's `db_maxconn`, not just under an arbitrary absolute
  cap — a full connection pool raises rather than blocking, aborting the
  whole batch instead of just one attachment.
- **`ir.cron`'s model class name/casing**: whatever test suite patches
  `_trigger` on the cron model needs the exact class name/casing used on
  that branch's `ir_cron.py` — this has changed across versions.
- **Domain-combinator API**: whether `odoo.osv.expression.AND(...)` or a
  newer `Domain.AND(...)`-style API (or something else entirely) is the
  supported way to combine domains varies by branch — check core before
  assuming either exists.
- **`_get_path`/`_file_read` signatures**: some branches' `_file_read` may
  accept a `size`/range parameter that others don't; some branches may not
  expose a separate `_get_path()` hook at all and instead compute the
  on-disk path inline inside `_file_write()`. Re-check core's
  `ir_attachment.py` on the target branch before assuming a hook exists or
  matches a given signature — a mismatched `super()` call raises
  `TypeError` (or a `NameError`/`AttributeError` for a missing hook) rather
  than failing gracefully.
- **CORS handling assumes presigned-URL reads**: the CORS setup exists
  because attachment reads redirect the browser to an S3 URL fetched
  cross-origin from Odoo's own domain. A branch or design where content is
  always proxied through Odoo instead doesn't need the CORS step, and
  adding it there would be dead code (or actively confusing, since it
  configures a bucket policy nothing then relies on).
