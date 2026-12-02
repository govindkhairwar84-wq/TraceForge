# C2 Time-Travel Forking — design (offline; NOT implemented)

**C1 gate first.** C2 starts only after `SMOKE OK` from `smoke.sh`. C1 currently open. No proxy/replay changes for C2 yet.

## Corrections to naive draft

- **WAL v1 has NO header line** (append-only JSONL; first line is a `request`). `forked_from` cannot go in a WAL header without a WAL change.
- **C1 proxy `step` is currently `null`.** C2 must assign per-`run_id` monotonic `step`. `parent_seq` already links request↔response; `event_id` correlates.
- **Recorded key today** = `match_key(method, url, body_sha256)`. Non-deterministic re-runs need normalization (below).

## `forked_from` — sidecar AND in-band (point 1)

```json
{ "wal_sha256": "<sha256 of source .wal>", "step": N, "event_id": "...", "parent_seq": ... }
```

- Written **both** as `fork.wal.forked_from.json` **sidecar** AND **additive `forked_from` field on the first `request` line**.
- Replay **checks both**; if both present they must match; `wal_sha256` mismatch → **reject**; `step` mismatch → **reject**. Never silently serve.
- If sidecar lost (copy/upload/CI artifact) in-band field still verifies. WAL v1 readers ignore unknown fields.

## `step` (point 3)

- `step` = **request arrival order**, per `run_id`, **atomic monotonic** (thread-safe for concurrency). Filled by C2 proxy.
- `parent_seq` links request↔response; `event_id` correlates flow. 
- **`step` is cross-check only**, NOT the prefix matching key (see next).

## Matching key + non-determinism (point 2)

Base `match_key(method, url, body_sha256)`. C2 adds **configurable normalization** applied to recorded + incoming before hashing:

```yaml
match:
  ignore_fields: []  # DEFAULT khaali; nothing normalized unless explicitly listed (e.g. ["timestamp","request_id"])
  normalizers:
    - { field: "**", kind: "uuid->X" }
    - { field: "**.timestamp", kind: "iso8601->X" }
    - { field: "**.tmp_path", kind: "tmppath->X" }
    - { kind: "trim-json-keys" } ...
  # body_sha256 computed on NORMALIZED body
```

- Recorded prefix uses normalized key. Incoming normalized identically. 
- **`ignore_fields` DEFAULT = `[]`; nothing normalized unless explicitly listed.** Never auto-ignore semantic fields (`model`,`messages`,`system`,`tools`,`role`,`content`,`temperature`,`stream`,`tool_choice`,`max_tokens`,...). Safe normalizers (uuid→X, iso8601→X, tmppath→X) opt-in. 
- **Conservative:** with no `ignore_fields`, timestamp change → different key → **`Divergence`.**
- **Only cosmetic diffs (timestamp/UUID/tmp path) → replay; semantic change → `Divergence`.** 
- **Test:** **default `ignore_fields=[]`** + change only `timestamp` → **`Divergence`**; **explicit `ignore_fields=["timestamp"]`** + timestamp-only change → prefix replays; **semantic change (`model`/`messages`/`tools`) → `Divergence`** regardless. 
- `Divergence` = explicit error; **never silently live**. 

## Prefix matching `(key, occurrence)` (point 3)

- Prefix 1..N-1 ordered replay. **Matching key = `(match_key_normalized, occurrence_index_per_key)`.** `occurrence` = count of identical keys so far. 
- `step` **not** required to equal for concurrency; **cross-check** `step` monotonic per `run_id` + `parent_seq`, `Divergence` on inconsistency. 
- **Concurrent/parallel tool calls** replay per-key FIFO + occurrence; not always `Divergence`. 
- **Order:** per-key FIFO (C1) + occurrence; C2 adds **global step ordering** for strict fork reproducibility. 

## Fork flow

```text
fork --wal run.wal --at N --edit step_N_request.json --out fork.wal [--workspace-snapshot DIR]
```

- verify `forked_from` (sidecar + in-band); 
- **Steps 1..N-1**: replay ordered `(key,occurrence)`; `Divergence` on order/key/occurrence mismatch; incomplete not served; recorded errors → connection reset; 
- **Step N**: edited request → **live upstream**; `Divergence` checks recorded prefix only, **not** edited N; 
- **After N**: live pass-through; record `fork.wal`. 

## Streaming entries in prefix (point 4)

- Recorded **streaming SSE** entries with `body_complete=true`, `truncated=false`, `body_sha256`, raw body. 
- Replay serves **same raw bytes**; in `full` mode **same chunking** + `b""` ordering; preserve `content_encoding`. 
- `body_complete=false` / `truncated=true` / no-response-line **not served**. `sse_events` optional. 
- **Dependency:** verify `b""` ordering, `chunks`, on-wire gzip, real SSE via **C1 live smoke** first. 

## Recorded errors → connection reset

Recorded `response=null` + `error` replayed as `RecordedError`; in real replay runtime → **connection reset/close**; **no fake HTTP 200/5xx**; incomplete not served. 

## Side effects (honest)

Proxy sees **HTTP only**. Local shell/file tools invisible. 

- workspace snapshot per step; restore N-1 on fork. 
- **NOT "zero duplicate side-effects" by default.** `http-only` replays HTTP; tools re-execute. Requires **workspace restore + idempotent tools + agent resume OR capture tool events**. `full` mode later; not asserted. 

## `http-only` vs `full`

- `http-only` (default): replay HTTP; `Divergence`; `RecordedError`→connection-reset. 
- `full`: + workspace snapshot/restore + tool-event capture + idempotency/resume + streaming chunk-faithful replay. 

## Offline tests (C2 implement time)

1. 1..N-1 replay; N+1 live. 
2. order/key/occurrence mismatch → `Divergence`. 
3. `forked_from` `wal_sha256`/`step` mismatch (sidecar vs in-band) → reject. 
4. `RecordedError` → connection reset. 
5. edited N → live; prefix-only `Divergence`. 
6. normalizer: timestamp-only change replays; semantic change `Divergence`. 
7. parallel requests `(key,occurrence)`. 
8. streaming SSE same raw (+chunking in `full`); incomplete not served. 

## Known gaps (implement at C2; NOT implemented now)

1. **`NEVER_IGNORE` field in `ignore_fields` → `MatchConfigError`.** Explicitly listing a semantic field
   (`model`,`messages`,`system`,`tools`,`role`,`content`,`temperature`,`stream`,`tool_choice`,`max_tokens`,...)
   must **fail fast**, not silently "neither ignore nor accept". Currently `_drop_fields` silently keeps it. 
2. **Normalizer + `NEVER_IGNORE` `content`.** `NEVER_IGNORE` blocks **removing** a field, not normalizing its
   string values. Practical conflict: timestamp/UUID inside `messages[].content`. 
   - Design: opt-in normalizers (`uuid->X`,`iso8601->X`,`tmppath->X`) apply to matching strings **including
     inside `messages[].content`** (**documented exception** to conservative matching), BUT **not** to semantic
     scalars `model`,`role`,`name`,`stream`,`tool_choice`,`temperature`,`max_tokens`,... 
   - **Current honest gap:** `_walk_strings` applies normalizers inside `content` **and** on `model`/`role`
     string values. At C2, protect semantic scalars. 
   - **Test plan:** `uuid->X` inside `messages[].content` → **same key**; **other content text change →
     `Divergence`**; `model` value not normalized. 

## Open question

Which agent? Tools local shell/file vs HTTP/MCP? Answerable only by user. Drives side-effect mode. Unknown → `http-only` safe default.
