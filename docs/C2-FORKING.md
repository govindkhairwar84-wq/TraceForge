# C2 Time-Travel Forking

This document describes the current fork-related components and their
boundaries. C2 is not one indivisible feature: the offline fork core and the
two live-fork integrations have separate scopes.

## Implementation map

| Component | Current scope |
|---|---|
| C2.2 — `traceforge/fork.py` | Offline recorded-prefix replay, explicit divergence handling, fork provenance and recorded-error handling |
| C2.5 — `traceforge/live_fork.py` | Live-fork integration using an injected upstream callable and workspace snapshot restoration |
| C2.6 — `traceforge/native_live_fork_mitm.py` | Separate native mitmproxy forwarding integration; no injected upstream callable |

The module implementations and their tests are the source of truth for
supported behavior. This document does not claim that every originally
proposed C2 feature or every `full` mode capability is complete.

## WAL and fork provenance

WAL v1 is append-only JSON Lines and has no header line. Its first line is a
request event. Fork provenance is therefore represented outside the WAL as
well as in-band:

- A `forked_from` sidecar records the source WAL hash and fork boundary
  metadata.
- The first request line in the child WAL can carry additive in-band
  `forked_from` metadata.
- The provenance implementation verifies the available metadata and rejects
  mismatches rather than silently accepting inconsistent ancestry.
- The original WAL is not modified by the fork operation.

The sidecar and in-band representation are additive; they do not introduce a
new WAL header.

## Matching and normalization

The original `match_key(method, url, body_sha256)` behavior remains available.
The additional normalized matching path is opt-in:

- `ignore_fields` defaults to an empty collection. Nothing is removed by
  default.
- `NEVER_IGNORE` fields such as `model`, `messages`, `system`, `tools`,
  `role`, `content`, `temperature`, `stream` and other semantic request
  fields are preserved by `_drop_fields`, even if explicitly listed in
  `ignore_fields`.
- In the replay normalization path, this preservation does not raise
  `MatchConfigError`. The loop-detection configuration path separately
  rejects forbidden ignore fields with `ValueError`.
- Supported opt-in string normalizers include `uuid->X`, `iso8601->X` and
  `tmppath->X`.

**Important normalization limitation:** `_walk_strings` recursively applies
an enabled normalizer to every string value in the JSON structure. This
includes strings inside `messages[].content` and semantic scalar values such
as `model` and `role`. `NEVER_IGNORE` prevents field removal; it does not
protect string values from normalization. A matching UUID or timestamp in
semantic content can therefore be normalized when that normalizer is enabled.

Use normalizers only when this behavior is acceptable for the workload.
Without explicit ignore fields or normalizers, changes remain part of the
matching input and can produce a `Divergence`.

## Prefix replay and divergence

The fork flow uses a recorded prefix and an explicit boundary:

- Recorded calls before the boundary are replayed from the source WAL.
- A mismatch in the recorded prefix is an explicit `Divergence`; it is not
  silently converted into a live request.
- The selected boundary request is the point at which the fork transitions
  to live execution in the applicable live-fork integration.
- Recorded errors are treated as errors. They are not turned into fabricated
  successful HTTP responses.
- Incomplete recorded responses are not treated as complete replay results.

Request `step`, `event_id` and `parent_seq` provide ordering and correlation
information. `parent_seq` links a response to its request; `event_id`
correlates events. Do not treat `step` as a substitute for request matching.

## C2.5 — injected-upstream live fork

`traceforge/live_fork.py` provides a live-fork integration with an injected
upstream callable. Its documented scope includes the explicit fork boundary,
workspace snapshot restoration, child-WAL recording and preservation of the
source WAL.

This is an injected-upstream interface. It should not be described as proof
of successful traffic to a real external AI provider.

## C2.6 — native mitmproxy live fork

`traceforge/native_live_fork_mitm.py` is a separate integration that lets
mitmproxy perform native forwarding rather than receiving an injected
upstream callable.

Its module contract describes:

- Replaying the recorded prefix and restoring the selected workspace state.
- Rewriting the request for the native forwarding boundary where applicable.
- Recording the actual forwarded response or an honest error in the child WAL.
- Writing the child WAL atomically using a temporary file and replacement.
- Leaving the source WAL unchanged and cleaning up a partial temporary file
  on failure.

The repository contains a mitmdump integration test using a local fake HTTP
upstream. That is a local integration test, not an external-provider test.
Whether a mitmdump-dependent test ran in a particular CI run depends on
whether its runtime prerequisite was available; skipped tests must not be
reported as passed executions.

## Streaming and incomplete responses

Streaming replay has additional correctness requirements: raw response bytes,
chunk boundaries, empty-chunk ordering and content encoding can matter.
Do not infer byte-for-byte or chunk-for-chunk equivalence for every streaming
provider or encoding from the existence of the fork components.

Incomplete or truncated responses must not be presented as complete recorded
responses. Provider-specific streaming behavior should be claimed only when
the corresponding real-traffic test has actually been performed.

## Side effects and supported boundaries

TraceForge observes HTTP traffic. Local shell commands, file operations and
other tools outside the HTTP proxy are not automatically captured.

Consequently:

- HTTP replay alone does not guarantee zero duplicate side effects.
- Workspace snapshot restoration does not make arbitrary external operations
  reversible.
- Idempotent tools, controlled agent resumption or explicit tool-event
  capture may be required for a safer workflow.
- The conservative default is HTTP-only behavior; do not claim complete
  agent-environment time travel unless the relevant tool and workspace
  behavior is captured and verified.

## Related references

- [`../README.md`](../README.md) — installation, verified scope and safety.
- [`WAL.md`](WAL.md) — WAL schema and event format.
- `traceforge/fork.py`, `traceforge/live_fork.py` and
  `traceforge/native_live_fork_mitm.py` — implementation entry points.
