# s3_filestore — feature reference for future backports

This document describes what the module does in version-agnostic terms, for
use when backporting it to other Odoo branches (13.0-17.0 and beyond, or a
future 19.x/20.x). It intentionally avoids naming specific hook signatures as
guaranteed — check the target branch's `ir_attachment.py` first (see "18.0
core-API adaptations" and "Known edge cases to re-verify per target version"
below).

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
- `s3_filestore.public_url` — optional CDN/public-bucket base URL. When set,
  a `public=True` attachment (or `website.logo`/`favicon`) is served by
  rewriting its key onto this base instead of a short-lived presigned URL —
  see "Public/CDN URL serving" below.
- `s3_filestore.public_cdn_all_attachments` — optional boolean, defaults to
  `False`. When set, the Kanban-card/Gantt-thumbnail/avatar-widget preview
  fields (`image_128`, `image_256`, `avatar_128`, `avatar_256`) are served
  from `s3_filestore.public_url` regardless of their own `public` flag (still
  a no-op unless `public_url` is also configured) — see "Public/CDN URL
  serving" below for the security trade-off this makes.
- `s3_filestore.access_key_id`, `s3_filestore.secret_access_key` — static
  credentials; falls back to boto3's default credential chain (IAM role,
  env vars, etc.) when unset.
- `s3_filestore.sync_concurrency` — how many attachments are migrated in
  parallel per cron run (bounded ceiling; see "Background sync" below).
  Defaults to `1` in code (raise only once verified against the modules
  actually installed — see "Known edge cases" below for why concurrency is
  not free here).
- `s3_filestore.sync_batch_size` — how many attachments a sync cron pass
  moves before checking its time/CPU budget (defaults to 100).
- `s3_filestore.sync_chunk_timeout` — ceiling in seconds on waiting for one
  concurrent sync chunk to finish before the cron abandons it for this run
  (defaults to 900). Bounds the cron job against a hung worker (a boto3 call
  with no socket timeout, a genuine DB lock wait).
- `s3_filestore.object_cache_control` — Cache-Control value stored on
  uploaded objects; set to the literal string `none` to store none.
  Defaults to a long immutable cache, since keys are content-addressed and
  their bytes can never change.
- `s3_filestore.public_max_age` — max-age for a public redirect that carries
  no cache-buster (defaults to 300s); does not affect requests that carry
  `unique=`, which already get an immutable long-lived cache from the
  controller.
- `s3_filestore.cors_allowed_origins` — optional comma-separated override;
  defaults to `web.base.url` if unset. Needed because attachment reads are
  served via presigned/public URLs the browser fetches directly from the
  bucket (cross-origin from Odoo's own domain), and the website editor's
  own CORS preflight (`HEAD` + `Content-Type` exposed) depends on it too.
- `s3_filestore.sync_stale_timeout` — how long a sync/repair/reconcile run
  can claim to be "running" with no forward progress before a new manual
  trigger is allowed to start another one anyway (defaults to 3600s);
  guards against a crashed worker permanently wedging the "already running"
  check.
- `s3_filestore.reconcile_batch_size` — keys per reconciliation merge window
  (defaults to 10000); see "Consistency reconciliation" below.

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
  the same database. `_file_write()` also sets the object's `Content-Type`/
  `Metadata`/`Cache-Control` (see "Object metadata correctness" below) and
  transparently switches to a multipart upload above a size threshold (see
  "Multipart upload" below).
- `_file_read()` — read content back by stored filename; optionally bounded
  to the first `size` bytes, used by the metadata-repair pass to sniff a
  mimetype without downloading a whole object.
- `_file_delete()` — called when an attachment's content becomes
  unreferenced; deletes the remote object once the local refcount (other
  `ir_attachment` rows sharing the same `store_fname`, since content is
  deduplicated by checksum) hits zero.
- `_to_http_stream()` — how content is served over HTTP; this module
  redirects to a public/CDN URL when configured and applicable, else a
  short-lived presigned S3 URL, rather than proxying bytes through Odoo —
  except for CSS/JS asset bundles (root-relative `url()` references break
  if served from a different origin) and a resize request reaching
  `ir.binary` (core cannot transform a redirect stream), both of which are
  streamed through Odoo instead. See "Public/CDN URL serving",
  "Redirect caching correctness", and "Image resize passthrough" below.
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
synced / pending / empty counts) into cached `ir.config_parameter` values,
so the live dashboard only ever reads a cache rather than scanning the
attachment table on every poll. The refresh runs in its own savepoint
(`_refresh_s3_stats_safe()`) so a failed stats refresh can never roll back
the sync work that already committed around it.

Per-slot progress (which attachment id/name/size each concurrent worker is
currently handling) is written to `ir.config_parameter` during a sync run
and cleared when the run ends, so a live dashboard can poll and show
"N thread(s) syncing now" without needing a push channel.

### Sync integrity hardening

A migration run must never leave a dangling pointer or lose bytes:

- Each attachment is relocated inside its own DB savepoint
  (`cr.savepoint(flush=True)`). Core writes `store_fname` (already carrying
  the new backend's marker) and flushes it *before* it writes the new
  payload; without a savepoint, a failed upload between that flush and a
  batch commit leaves a row permanently claiming an object that was never
  written. A `no_document`/`tracking_disable`-equivalent context (whatever
  the target branch's own escape hatches are called) should be applied to
  every relocation write too, so moving bytes between backends never
  triggers unrelated model recomputes (thumbnail regeneration, chatter
  posts) that can themselves fail or race under concurrent workers.
- A row whose source payload reads back empty despite claiming content (a
  non-empty `store_fname` or a stale non-zero size) is a filestore
  integrity problem, not a result to write back silently — it is logged
  and left untouched (the dangling pointer stays diagnosable) rather than
  "fixed" into an anonymous empty attachment.
- Deleting the *old* copy of a row's content during a relocation is
  deferred until the new copy's write has actually committed (a
  `defer_delete`-style context flag plus a reclaim step afterwards), not
  done eagerly the way core's own local-to-local `_set_attachment_data()`
  does it. Eager delete-then-write is safe when the "delete" is just
  marking a local file for later GC, but not when the old copy lives on the
  remote backend and the delete is immediate: a savepoint rollback can
  restore the pointer but not an object that is already gone.
- A batch that raises should retry; a batch that raises the *same* rows
  forever should not be retried forever. Rows that fail are stepped over
  for the rest of that run (tracked in-memory, never persisted, so a
  transient outage is retried fresh on the next cron tick) rather than
  aborting the whole run or spinning on a row that cannot converge.
- A concurrent chunk worker should catch its own transaction-serialization
  failures (two workers colliding on a cascaded delete outside either
  worker's own per-row savepoint) and turn them into retryable per-row
  failures for that chunk, rather than letting the exception escape and
  abort the worker.
- Dispatching concurrent chunks should collect every worker's result even
  when one raises (submit + inspect each future, not an eager
  `executor.map()` whose first exception discards every sibling's already-
  committed work from the caller's point of view), and should be bounded by
  an explicit wait timeout so one hung chunk cannot hold the whole cron
  job's row lock forever.
- A batch of concurrent work should invalidate the payload fields
  (`raw`/`db_datas`-equivalent) it pulled into the ORM cache once it's
  written, and scope prefetch to one row at a time while iterating a
  browsed batch — otherwise the first field access on the first row can
  pull every pending row's payload into cache at once, before a single
  byte has moved.

## Object metadata correctness

An uploaded object needs a correct `Content-Type`, or downstream consumers
(browsers rendering inline, the website editor's mimetype sniffing) get it
wrong:

- On upload, the content type is resolved in priority order: an existing
  attachment row's own declared mimetype (core's own
  `_compute_mimetype()`-equivalent already resolved this better than a raw
  sniff — it accounts for `_check_contents()`'s security neutering of
  XML/HTML-like uploads from untrusted users) beats a byte-sniff, which
  beats a generic fallback (`application/octet-stream`). A raw sniff alone
  answers `text/plain` for CSS/JS/SCSS and any SVG that doesn't start
  exactly with `<`.
- A **repair pass** (its own resumable, budget-bounded `ir.cron`, trigger-
  only — an operator runs it deliberately, it does not walk the whole
  bucket on a schedule) rewrites existing objects' metadata server-side
  (`copy_object` with a metadata-only directive, never re-uploading the
  bytes) when it has drifted from what would be uploaded today. Objects
  above a single-part-copy size ceiling are skipped, not force-copied.
  Every other system header already on the object (`ContentDisposition`,
  `ContentEncoding`, `ContentLanguage`, `Expires`, a website-redirect
  header) must be carried through the copy explicitly, since a metadata-
  replace directive replaces all of them, not just the ones this module
  models — a naive copy that omits them causes drift the next repair pass
  reports as needing yet another repair, forever.
- A **second, cheaper repair pass** flips a stored "synced" boolean flag
  (see "Per-attachment S3 visibility" below) for legacy rows whose local
  file is already gone but whose content already exists on S3 under its
  own content-addressed key (`head_object` confirmation, no bytes moved) —
  distinguishing "already synced under someone else's upload" from
  "genuinely still pending its own upload".

## Timeouts, retries and post-commit delete

- boto3 resource uses `BotoConfig`: connect 10s, read 60s, standard retries (5 attempts); override with
  `s3_filestore.connect_timeout`, `s3_filestore.read_timeout`, `s3_filestore.max_retries` (invalid/<=0 -> default).
- `_delete_s3_object_if_unreferenced` only schedules a `cr.postcommit` callback; `_s3_postcommit_delete` re-checks
  committed references on a fresh cursor, then deletes. A rollback cannot orphan a row.
- `_file_read` closes the response body. Timed-out sync chunks get a cancel event (`SYNC_CANCEL_KEY`); the repair
  pass waits with a bounded timeout.
- `_find_by_s3_public_url` only resolves `public=True` attachments.

## Multipart upload

A single `PutObject`/`UploadPart` call has a hard object-size ceiling (5
GiB on S3 and most compatible stores). `_file_write()` uses a managed
upload helper (`bucket.upload_fileobj(..., Config=<transfer config with a
multipart threshold>)`) instead of a bare `.put()`, so an attachment at or
above that ceiling transparently uploads in parts instead of failing
outright. The same ceiling gates the metadata-repair pass's server-side
copy, which cannot single-part-copy an object that large either.

## Public/CDN URL serving

Presigned URLs are short-lived by design (a shared cache must not be
allowed to serve one past its signature's own expiry) and therefore
uncacheable by a CDN. For an attachment already flagged `public` in Odoo
(and for `website.logo`/`favicon`, which core never sets `public=True` on —
their access control runs through the owning record's own ACL instead), a
configured `s3_filestore.public_url` base lets `_to_http_stream()` redirect
to a stable, CDN-cacheable URL instead. A private attachment, or a public
one with no `public_url` configured, always falls back to a presigned URL.

Setting `s3_filestore.public_cdn_all_attachments` overrides the per-attachment
`public` check, but only for attachments whose `res_field` is one of
`_S3_PUBLIC_CDN_FORCED_FIELDS` (`image_128`, `image_256`, `avatar_128`,
`avatar_256`) — `_s3_public_cdn_forced()` checks the field name before it
even reads the config parameter. These are the small preview sizes
`image.mixin`/`avatar.mixin` define and are what Kanban card images, Gantt
row thumbnails (`web_gantt`'s `thumbnails=` view attribute), and the
`avatar_user` widget actually request; `image_512`/`image_1024`/`image_1920`
(full form-view images) and plain document attachments with no `res_field`
are never affected, whatever this flag is set to. This is an explicit,
off-by-default performance/security trade-off: it removes the presigned-URL
round trip (and its ~5-minute re-sign cost) from the thumbnails loaded by
views such as Employees or Products, at the cost of making those thumbnails'
URLs permanent and unsigned. The *first* fetch of an attachment is still
gated by Odoo's normal read-access check (this flag only changes what
happens to the URL afterward), but anyone who obtains a URL after that can
fetch that thumbnail indefinitely, even once their Odoo access to it is
revoked.

Note that `avatar_128`/`avatar_256` are included in the allowlist for
forward-compatibility and to match the field's naming convention, but as of
this writing no model in Odoo core (`ce`/`ee`) or this addons repo stores
`avatar_128`/`avatar_256` with `store=True` — `avatar.mixin`'s
`_compute_avatar_128()` overrides are all non-stored computes. Odoo's
`Binary._get_attrs()` forces `attachment=False` on any non-stored
Binary/Image field, so no `ir.attachment` row with `res_field='avatar_128'`
is ever created, and `ir.binary._record_to_stream()` never reaches this
module's `_to_http_stream()` for it — it computes the bytes in Python from
the stored `image_128` field instead. In practice, today, this setting's
real effect is entirely through `image_128`/`image_256`.

An editor save that resolves a `<img src>` pointing at this public/CDN base
back to its own attachment (rather than re-downloading the bytes) is a
correctness requirement of this feature, not an optional nicety — see
"Website editor correctness" below for why.

## Redirect caching correctness

A redirect-type response has two different caching regimes depending on
what it points at, and getting this wrong either serves a stale pointer
past a rename or hands a shared cache a URL that will 403 once it expires:

- A redirect to a **presigned** URL must never be cached longer than the
  signature itself is valid, and must never be marked `immutable` (an
  immutable cache is exactly the failure mode above).
- A redirect to a **public/CDN** URL carries no such constraint by itself,
  but the *request* that produced it might: a `/web/image/<xmlid>`-style
  request with no cache-buster in its own URL must not be cached as long as
  one that does carry a `unique=`/content hash, or a client that hits the
  no-buster path once is stuck on a stale content-addressed key
  indefinitely.
- Whatever framework-level "redirect stream" primitive the target branch
  uses for a `type='url'` response should be checked for whether it honors
  the same cache-control kwargs (`unique=`, `nocache=`, `as_attachment`)
  the download controllers compute for a normal (non-redirect) response —
  it is easy for a redirect-type stream to silently drop them and let
  whatever `max_age` it was constructed with win unconditionally,
  regardless of what the actual request asked for.
- A download (`as_attachment=True`) of a *shared*, content-addressed object
  cannot carry a per-attachment filename on the object itself (the same
  bytes back several attachments with different names). Serving the right
  filename to a downloading client without proxying every download through
  Odoo means re-signing the URL with a response-content-disposition
  override at request time — which then also has to shrink the cache
  lifetime back down to the (now freshly generated) signature's own expiry,
  even though the *unsigned* version of the same URL would have been safe
  to cache far longer.

## Image resize passthrough

Core's binary-serving layer redirects a browser straight to a `type='url'`
stream when the backend produces one, and gives up on resizing/cropping
once it has done so — it cannot transform bytes it never downloaded. When
an `ir.binary`-equivalent image-serving hook is asked for an explicitly
resized/cropped rendition (not just the raw original), this module must
force its own `_to_http_stream()` to stream the actual bytes through Odoo
for that one request instead of redirecting, so core's own resize pipeline
still runs. This has to be scoped narrowly (a context flag consulted only
by this module's own override, set on both the calling model and the
target record) so it does not leak into the general request context and
force every unrelated image on the page through the same downgrade.

## Per-attachment S3 visibility

An admin auditing storage needs to see, per attachment, whether it is on S3
and how to reach it directly:

- A non-stored computed field resolves to the same URL `_to_http_stream()`
  would redirect to (public/CDN first, presigned fallback), restricted to
  administrators, with a UI action that opens it in a new tab. Computing it
  eagerly for every row in a list view is wasteful (it may call out to the
  bucket for a presigned URL) — restrict it to the form view and an
  explicit action button, not a default list column.
- A **stored, indexed** boolean flag (recomputed off `store_fname`) records
  whether a row is currently S3-backed, cheap enough to filter and group by
  in a list view without touching the bucket. This is a separate concept
  from the non-stored URL field above: the boolean is a cheap always-
  correct-per-write derived fact, while the URL is an expensive, request-
  time-only convenience.
- **Any raw-SQL query that filters on this stored-compute flag must flush
  it first.** A row written earlier in the same still-open transaction can
  have its new boolean value sitting in the ORM's pending-recompute queue
  with nothing yet in the column a plain `cr.execute()` reads — and
  `flag = false` in SQL does not match a column that reads back `NULL`, so
  such a row is silently skipped rather than erroring. This bites hardest
  in exactly the shape a test suite naturally hits (create a row, then
  immediately query for it by raw SQL, all inside one transaction) and is
  easy to miss in production, where a commit boundary between the two
  steps usually flushes it first — until a cron job's own loop creates and
  raw-SQL-selects within the same uncommitted run. `flush_model([<the
  flag>])` immediately before the query is the fix; this is a general ORM
  hazard, not specific to any Odoo version, and applies wherever this
  backport target's own raw-SQL selectors filter on a stored compute field.

## Website editor correctness

Two failure modes are specific to the website/page editor and worth
tracking as their own feature area when backporting to a branch that has
one:

- **Placeholder corruption loop**: core identifies an editor image by the
  *path* of its `<img src>` URL. A public/CDN URL (see above) matches
  neither the `/web/image/...` path shape nor a local static-asset path, so
  saving falls through to a generic "download this URL and decode it"
  path — which cannot read every format the original upload could (SVG,
  notably, if the download step pipes through a general-purpose image
  library). The failed decode is then persisted as an empty field, which
  core serves back as its own placeholder image with HTTP 200 — which,
  being same-origin, the editor happily reads back and re-persists *over
  the user's real image*, and every retry reproduces the corruption. The
  fix is two-layered: resolve a URL matching this module's own public/CDN
  base straight back to its attachment (no re-download at all) before
  falling through to the generic path, and — as a last-resort guard, not
  the primary fix — refuse to ever persist bytes that hash to core's own
  known placeholder image over an existing field value.
- **CORS preflight for mimetype detection**: the editor's own image-mimetype
  detection and CORS-protection check both issue a `HEAD` request against
  the image URL and read `Content-Type` off the response. A bucket CORS
  policy that only allows `GET` and doesn't expose `Content-Type` fails
  that preflight silently, which then makes the editor treat every S3-
  backed image as CORS-protected — breaking canvas-based operations
  (crop, shape mask, format conversion) that require reading the image's
  pixels. The CORS setup step must allow `HEAD` and expose `Content-Type`,
  not just the read-related headers (`ETag`, ranges) a plain download
  needs.

## Consistency reconciliation

Sync integrity hardening (above) prevents a *known* migration from losing
data; it cannot detect bytes that went missing after the fact (a bucket-
side deletion, a lifecycle rule, cross-account mistakes) or objects the
bucket holds that no row references (a leaked upload, a half-finished
migration). A separate, read-only, weekly-by-default `ir.cron`:

- Streams both sides — every `s3://`-marked pointer in the database and
  every object key in the bucket under the configured prefix — in
  ascending, byte-sorted windows, and merges them like a sorted-merge join
  rather than loading either side fully into memory. The merge must sort
  in the same byte order the bucket's own listing API uses; if the
  database's default collation is not byte order (most non-`C` collations
  aren't), the query must force one, or the merge silently mispairs keys
  the day someone's `key_prefix` contains punctuation the two orders treat
  differently.
- Distinguishes **missing** (a row points at an object that is not there —
  genuine, unrecoverable-from-here data loss; the only remedy is a backup
  restore) from **orphaned** (an object no row references — reported only,
  never deleted, since two databases can legitimately share one bucket and
  a delete driven by one database's row set would destroy the other's
  data) from **out-of-prefix** (a row whose pointer doesn't match the
  currently configured prefix — a configuration fact from a prefix changed
  after the fact, not data loss, and must be counted separately or every
  such row is reported as a false "missing").
- Confirms every candidate before reporting it: a naive set-difference of
  two snapshots taken minutes apart produces false positives from
  in-flight writes and deletes, not just genuine drift. A missing
  candidate is re-checked against the database (did the row get deleted
  since the snapshot?) and then against the bucket directly
  (`head_object`) before being counted; an ambiguous check result (a
  transient error, not a definite "not there") is reported as a check
  failure, never as data loss — a checker that cries wolf on a transient
  500 stops being trusted.
- Runs unconditionally once a bucket is configured, independent of whether
  the *current* storage backend is still S3 — pointers written while S3 was
  the active backend remain reconcilable (and remain able to go missing)
  during and after a sync-back to local storage, which is exactly when an
  operator most wants to know.
- On a database recognized as a neutralized copy of production (see
  "Neutralized-database behavior"), this must refuse to run at all rather
  than quietly reporting numbers about a bucket that belongs to a different
  database than the one being inspected — a false alarm from the one
  feature whose entire job is to be trusted is worse than no signal.

## Neutralized-database behavior

**This is a CICDoo/staging-platform concept (a `database.is_neutralized`
system parameter), not stock Odoo** — most target branches for a backport
won't need it unless they run on the same platform. Where it exists, its
contract is:

- Forces `_storage()` to `'file'` so a neutralized copy of a production
  database never talks to the real S3 bucket for *new* writes.
- Blocks new S3 writes, CORS configuration, and sync/repair/reconcile
  attempts with a clear `UserError`, so a developer poking at a neutralized
  staging copy gets a readable error instead of a silent wrong-bucket write
  or a confusing credentials failure.
- **Must not** block *reads* of attachment content that happens to still
  point at an S3 key (bucket lookup, presigned-URL generation, streaming
  the bytes through Odoo for an asset bundle) — a neutralized copy is a
  database, not a filestore, so every attachment that was S3-backed before
  neutralization stays S3-backed after it, and viewing/downloading them is
  completely legitimate. Blocking reads here is the single easiest-to-
  reintroduce regression in this whole module: it is one `if` check that
  looks harmless to add "for extra safety" next to the write-path checks,
  and it breaks viewing every S3-backed attachment on every neutralized
  copy the moment it lands.
- **Must not** block *deleting* the local `ir_attachment` row that happens
  to still point at an S3 key — that deletion has to silently skip the
  remote object instead of raising. Get this wrong and every attachment
  `unlink()` (and the GC autovacuum, which deletes in bulk) on a
  neutralized database starts throwing, because neutralized databases are
  never actually short of attachments pointing at S3 content from before
  neutralization.
- These two are the same class of mistake in both directions: it is easy to
  "simplify" by making the neutralized check uniform across *all* S3
  operations (blocking reads/deletes the same way writes are blocked, or
  conversely forgetting to block writes at all), and either simplification
  breaks something a real deployment depends on. Enumerate reads, writes,
  and deletes as three separate policies, not one flag.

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

## 18.0 core-API adaptations

This module was ported to 18.0 from a real, verified `19.0` branch tip (see
"Feature-parity verification method" below). Four genuine 18.0-core-API
gaps required deviating from a verbatim line-for-line port — three found by
reading the target branch's core before porting, a fourth (#4) only found by
actually running the ported test suite. Re-check all four explicitly on any
future backport target, since a different branch may have a different
subset of them (or none), and note the lesson of #4: static reading finds
API *shape* mismatches (a missing class, a different parameter list); it
does not reliably find *ordering* mismatches (the same hooks called in a
different sequence relative to when a row exists), which only running the
real behavior surfaces:

1. **No `odoo.fields.Domain` class.** 19.0 introduced a `Domain` type whose
   `Domain.custom(to_sql=..., predicate=...)` lets a domain leaf carry a raw
   SQL predicate (used here to express `octet_length(db_datas) > 0` — an
   *empty* bytea satisfies the legacy `('db_datas', '!=', False)` leaf,
   which is exactly the bug that let zero-byte rows stay "pending" forever).
   18.0's `odoo.osv.expression` has no equivalent raw-SQL leaf, and —
   critically, this cost a working session to discover the hard way —
   `Domain.custom()`'s SQL is re-evaluated *lazily, at search-compile time*,
   every time the domain is actually searched, even when the Python
   `Domain` object itself is built once and reused. A first attempt at this
   adaptation resolved the matching row ids **eagerly** via `cr.execute()`
   into a plain `('id', 'in', ids)` domain. That is observably identical
   for a one-shot `search()`, but it silently breaks every caller that
   builds the domain once and reuses it across a loop whose underlying data
   is changing — which several of this module's own tests do deliberately
   (`patch.object(Attachment, '_get_pending_s3_domain', return_value=scoped)`
   then `while Attachment._sync_batch_to_s3(): pass`), and which the
   production sync cron's own `_exclude_ids()` scoping relies on too. The
   frozen id set never shrinks as rows get migrated, so the loop never
   terminates — an actual infinite loop was reproduced running the ported
   test suite, not a hypothetical. **Adaptation used here instead**: fall
   back to the coarser, but genuinely lazy (re-evaluated by postgres on
   every real `search()` call), `('db_datas', '!=', False) AND
   ('file_size', '>', 0)` pair — the same one this module used before this
   port. It cannot catch the one narrow case `octet_length()` can (a stale
   non-zero `file_size` left over an empty `db_datas` from something that
   bypassed the ORM), and the two tests written specifically to require that
   precision (`test_get_pending_s3_domain_ignores_a_stale_file_size` and
   `test_stats_pending_count_matches_the_pending_domain`, the latter because
   it also asserts that `_refresh_s3_stats()`'s precise SQL and
   `_get_pending_s3_domain()`'s coarser one agree on a stale-file_size row —
   which, on this 18.0 port, they no longer do, by design) are skipped with
   this explanation rather than weakened to pass. Prefer
   laziness over precision whenever a domain object may be reused: check
   every such reuse site (test patches included) before choosing an
   eager-SQL adaptation for a domain-returning method on a branch without
   `Domain`. `Domain.AND([...])` calls elsewhere (combining otherwise
   ordinary list-domains, no raw-SQL leaf involved) became plain
   `odoo.osv.expression.AND([...])` calls — a pure syntax swap, no behavior
   change. Check whether the target branch has `odoo.fields.Domain` at all
   before assuming either API.
2. **`_file_read(self, fname)` has no `size` parameter on 18.0 core** (real
   19.0's is `_file_read(self, fname, size=None)`, used by the metadata-
   repair pass to sniff a mimetype without downloading a whole object).
   **Adaptation used here**: the local-storage fallback branch reads the
   whole file via `super()._file_read(fname)` and slices it in Python
   (`data[:size] if size is not None else data`) instead of forwarding
   `size=` to a `super()` call that would raise `TypeError`. Functionally
   identical for this module's own call sites (which only ever pass `size=`
   on the S3 branch), slightly wasteful only in the hypothetical case of a
   bounded read against a huge *local* file, which no code path here
   triggers.
3. **`ir.qweb.field.image` (the class an editor-save placeholder guard
   needs to override) lives in a different module depending on the
   branch.** On this 18.0 checkout it is defined in `web_editor`, and
   `html_editor` (the module the real 19.0 branch depends on for the same
   override) has no qweb-fields override at all. **Adaptation used here**:
   the manifest depends on `web_editor` directly. Before assuming either
   name on a different target branch, grep that branch's core/enterprise
   addons for `_name = 'ir.qweb.field.image'` and depend on whichever module
   actually defines it — depending on the wrong one either fails outright
   (module not found) or silently no-ops the override (class exists via a
   different, unrelated auto-install chain, but the override never
   attaches to it).
4. **`ir.attachment.create()` computes `_file_write()`-dependent values
   *before* inserting the row, on this 18.0 core** — confirmed by reading
   `create()` (values are built up across the whole `vals_list`, including
   the `_get_datas_related_values()` call that invokes `_file_write()`, and
   only then does `super().create(vals_list)` issue the actual INSERT) and
   by an isolated reproduction (`_file_write()` traced live during a real
   `create()` call: the object landed on the mocked bucket with
   `ContentType: text/plain` — a `guess_mimetype()` sniff of literal CSS
   bytes — even though the row's own `mimetype` field read back `text/css`
   immediately afterward). This means `_get_s3_declared_mimetype()`'s
   DB lookup (by `store_fname`) can never see the row a `create()` call is
   in the middle of creating — only a *different*, already-existing row
   sharing the same content-addressed key. The module's own comment
   (`_get_s3_declared_mimetypes()`'s docstring, ported verbatim from real
   19.0) claims "create() writes the rows first", which does not hold on
   this 18.0 core; whether it holds on real 19.0's actual core (not just
   this module's assumption about it) was not independently verified here.
   **Impact, scoped precisely**: only the *very first* upload of a given
   piece of content whose bytes `guess_mimetype()` cannot fingerprint
   (CSS, JS, SCSS, an SVG that doesn't start with a bare `<`, or a mimetype
   deliberately neutered to `text/plain` by core's `_check_contents()`) is
   affected — every other upload (anything `guess_mimetype()` can sniff, or
   any *second* attachment sharing an already-uploaded key) resolves
   correctly on the first write. **Adaptation used here**: none at the
   `_file_write()` level — no clean way was found to thread the in-flight
   `create()` values through core's fixed two-argument `_file_write(self,
   bin_value, checksum)` contract without either overriding `create()`
   itself (fragile: it would have to track core's exact per-record-vs-batch
   semantics across point releases) or breaking the "no `super()` signature
   surprises" rule. Instead, the module's own metadata-repair pass — which
   exists precisely to fix an object's `Content-Type` once its owning row
   *does* exist with the right `mimetype` — closes the gap on its next
   run, scheduled or triggered. The three tests this affects
   (`test_content_type_uses_declared_mimetype_for_unsniffable_svg`,
   `_for_asset_bundles`, `test_content_type_keeps_neutered_mimetype`) were
   adapted to drive `_repair_s3_object_metadata()` explicitly after create()
   and assert on the state *after* repair, rather than immediately after
   upload — a documented, honest change to what the test verifies, not a
   weakening of the assertion itself. A production deployment relying on
   this module should make sure the metadata-repair cron actually runs at
   least once after any bulk import of CSS/JS/unusual-SVG content, rather
   than assuming the very first upload already has the right `Content-Type`.

## Feature-parity verification method

Verifying "does this backport have everything a newer branch has" requires
comparing against that branch's **true current tip**, not whatever a local
tracking ref happens to already hold. A previous round of this exact port
concluded "zero gaps" while comparing against a local `origin/19.0` ref that
was 15 commits and ~4500 lines stale — `git fetch --all` had silently done
nothing (a branch that already has a local tracking ref is not
re-fetched by `--all` the way a brand-new one would be), and nothing
surfaced that staleness until an explicit refspec fetch was tried. Use:

```
git fetch origin +refs/heads/<branch>:refs/remotes/origin/<branch>
```

— the explicit refspec, every time, not `git fetch --all` — before drawing
any conclusion from a diff against a remote branch. Then, with a
trustworthy ref in hand:

- **Method-name-set diff**: `grep -oP '(?<=    def )\w+' <target>/models/ir_attachment.py | sort -u` on both sides
  and diff the two sorted lists. A name present only upstream is a feature
  or fix not yet ported; a name present only in the backport is either a
  target-branch adaptation (document it here) or dead code to remove.
- **`ir.config_parameter` key-literal diff**: `grep -oP "s3_filestore\.\w+" <target>/models/*.py | sort -u`
  on both sides. A key upstream reads/writes that the backport doesn't is a
  missing configuration lever or a missing dashboard/stats field, even when
  every method name otherwise matches (a method can exist on both sides
  and still not read a newer key).
- **Test-method-name diff**: same grep, against `tests/test_*.py`'s
  `def test_...` names. A test upstream has that the backport lacks is
  either an uncovered feature or, worse, a regression the backport
  currently has no way to notice.
- Expect the resulting delta to be limited to exactly the documented,
  intentional set: the four core-API adaptations above (including the three
  ported test changes adaptation #4 required), any deliberate
  version-string/dependency-name difference, and — if the backport target
  chooses not to touch an already-configured operator value — a documented
  default-only change (see the module's own version history for the
  `sync_concurrency` default example). Anything else in the diff is an
  unexplained gap and must be either ported or explicitly justified, not
  silently dropped.

## Known edge cases to re-verify per target version

- **Connection-pool sizing**: if the sync implementation opens a dedicated
  DB connection per concurrent worker (rather than sharing one cursor
  serially), the configured concurrency ceiling must leave headroom under
  the target instance's `db_maxconn`, not just under an arbitrary absolute
  cap — a full connection pool raises rather than blocking, aborting the
  whole batch instead of just one attachment.
- **Concurrency is not free even with headroom under `db_maxconn`**:
  relocating one attachment can cascade into writes/deletes on rows
  *outside* the chunk that attachment was assigned to (a dependent model's
  stored compute keyed off the attachment, e.g. a document-management
  thumbnail keyed off `checksum`). Two concurrent chunks whose *input* id
  sets are disjoint can still collide on such a cascaded write under
  `REPEATABLE READ`, surfacing as a serialization failure at flush or
  commit time rather than at the write that caused it. Whatever escape-
  hatch context flags the target branch's own dependent modules expose to
  suppress exactly that recompute (document-management's own
  `no_document`, tracking-disable flags, or equivalents) should be applied
  to every relocation write, and the default concurrency should stay at 1
  until raised deliberately against the actual set of modules installed —
  raising it blindly is what "hangs the suite outright on a fresh
  database" refers to in this module's own version history.
- **`ir.cron`'s model class name/casing**: whatever test suite patches
  `_trigger` on the cron model needs the exact class name/casing used on
  that branch's `ir_cron.py` — this has changed across versions. Confirmed
  concretely on this jump: real 19.0's tests patch
  `odoo.addons.base.models.ir_cron.IrCron._trigger`; this 18.0's class is
  still the lowercase `ir_cron` (`odoo.addons.base.models.ir_cron.ir_cron`).
  Every such patch in the ported test suite needed this one mechanical
  rename — check the target branch's actual class name before assuming
  either casing.
- **`res.users`'s groups field name**: real 19.0's tests write
  `self.env.user.write({'group_ids': [...]})`; this 18.0's field is still
  `groups_id` (singular, pre-rename). A test that writes the wrong name
  fails with `ValueError: Invalid field ... on model 'res.users'`, not a
  silent no-op, so this is easy to catch but still needs the same
  mechanical rename per target branch.
- **Domain-combinator API**: whether `odoo.osv.expression.AND(...)` or a
  newer `Domain.AND(...)`-style API (or something else entirely) is the
  supported way to combine domains varies by branch — check core before
  assuming either exists. See "18.0 core-API adaptations" above for what
  doing this wrong costs when the newer API also carries a raw-SQL leaf
  capability the older one doesn't have any equivalent for.
- **`_get_path`/`_file_read` signatures**: some branches' `_file_read` may
  accept a `size`/range parameter that others don't; some branches may not
  expose a separate `_get_path()` hook at all and instead compute the
  on-disk path inline inside `_file_write()`. Re-check core's
  `ir_attachment.py` on the target branch before assuming a hook exists or
  matches a given signature — a mismatched `super()` call raises
  `TypeError` (or a `NameError`/`AttributeError` for a missing hook) rather
  than failing gracefully.
- **CORS handling assumes presigned/public-URL reads**: the CORS setup
  exists because attachment reads redirect the browser to an S3 URL
  fetched cross-origin from Odoo's own domain, and because the website
  editor's own mimetype/CORS-protection detection issues its own
  cross-origin `HEAD` request. A branch or design where content is always
  proxied through Odoo instead doesn't need the CORS step, and adding it
  there would be dead code (or actively confusing, since it configures a
  bucket policy nothing then relies on).
- **`ir.qweb.field.image` / `ir.binary` override locations move around**:
  see adaptation #3 above — this is not specific to the 18.0↔19.0 jump and
  should be re-checked on every future target.
- **`ir.attachment.create()`'s ordering relative to `_file_write()`**: see
  adaptation #4 above. Verify this by *running* the content-type tests, not
  by reading `create()` alone — a static read of two branches' `create()`
  can look identical while still differing in exactly this way, and the
  failure mode (a wrong `Content-Type` on the very first upload of an
  unsniffable format) is easy to miss in a manual smoke test, since it
  self-heals the moment the metadata-repair pass runs once.
- **Database collation for the reconciliation merge**: see "Consistency
  reconciliation" above — a target database on a non-`C`/non-byte-order
  collation needs an explicit `COLLATE "C"`-equivalent forced in the query
  that lists database-side keys, or the merge silently mispairs keys once
  a `key_prefix` contains punctuation the two orders disagree on. This is
  a no-op on a database that already defaults to a byte-order collation,
  but must still be ported explicitly — it is a correctness requirement of
  the query, not an optimization to skip when it happens not to matter yet.
- **Stored compute backfill cost on upgrade**: a newly added stored,
  indexed boolean (or similar) computed off existing columns triggers a
  one-time compute-and-store pass over every existing row when the module
  upgrades. Instant on a database with a handful of attachments; worth
  flagging to whoever runs the upgrade on a target database with a very
  large `ir_attachment` table, since Odoo's own migration machinery does
  not chunk or report progress on that pass.
