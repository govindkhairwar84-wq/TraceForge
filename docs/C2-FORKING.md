# C2 Time-Travel Forking

This document describes the current fork-related components and their
boundaries. C2 is not one indivisible feature: the offline fork core and the
two live-fork integrations have separate scopes.

## Implementation map

| Component | Current scope |
|---|---|
| C2.2 — `cassetteagent/fork.py` | Offline recorded-prefix replay, explicit divergence handling, fork provenance and recorded-error handling |
| C2.5 — `cassetteagent/live_fork.py` | Live-fork integration using an injected upstream callable and workspace snapshot restoration |
| C2.6 — `cassetteagent/native_live_fork_mitm.py` | Separate native mitmproxy forwarding integration; no injected upstream callable |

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

`cassetteagent/live_fork.py` provides a live-fork integration with an injected
upstream callable. Its documented scope includes the explicit fork boundary,
workspace snapshot restoration, child-WAL recording and preservation of the
source WAL. Boundary replay is validated before the workspace is restored, and
each live request is written to the child WAL before the upstream call
(request-first). The child WAL is published with no-overwrite semantics; the
sidecar is written only after the child exists.

This is an injected-upstream interface. It should not be described as proof
of successful traffic to a real external AI provider.

## C2.6 — native mitmproxy live fork

`cassetteagent/native_live_fork_mitm.py` is a separate integration that lets
mitmproxy perform native forwarding rather than receiving an injected
upstream callable.

Its module contract describes:

- Replaying the recorded prefix, validating the post-boundary calls, and then
  restoring the selected workspace state.
- Rewriting the request for the native forwarding boundary where applicable.
- Writing each live request to the child WAL before native forwarding, then
  recording the actual forwarded response or an honest error (request-first).
- Writing the child WAL atomically with no-overwrite semantics (an existing
  child is preserved), using a temporary file.
- Leaving the source WAL unchanged and cleaning up a partial temporary file
  on failure. A fork-setup failure kills that flow instead of silently
  forwarding it unrecorded.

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

CassetteAgent observes HTTP traffic. Local shell commands, file operations and
other tools outside the HTTP proxy are not automatically captured.

Consequently:

- HTTP replay alone does not guarantee zero duplicate side effects.
- Mitigation, not a guarantee: live requests with side-effect-capable
  methods (not GET/HEAD/OPTIONS) receive a deterministic `Idempotency-Key`
  header in both live-fork paths (injected upstream and native mitmproxy),
  derived from the source WAL and the live request's identity/occurrence,
  unless the caller already supplied one. Re-running the same fork reuses
  the same key, so an upstream that honours idempotency keys can
  deduplicate the repeated live call. Local tool effects, non-idempotent
  APIs, and external systems are still not made exactly-once.
- Workspace snapshot restoration does not make arbitrary external operations
  reversible.
- Idempotent tools, controlled agent resumption or explicit tool-event
  capture may be required for a safer workflow.
- The conservative default is HTTP-only behavior; do not claim complete
  agent-environment time travel unless the relevant tool and workspace
  behavior is captured and verified.

## Workspace snapshot/restore security (TF-07)

The workspace code is a safety boundary, not a sandbox. It is designed for the
case where directory entries (names) can be changed by another process while a
snapshot or restore is running.

**Threat model.** An attacker can rename or replace a directory component of a
workspace path with a symlink (or a different real directory) between the
initial scan and the later read, copy or restore. Without protection, opening
`root/sub/final/f` would follow a swapped `sub` symlink and read
`outside/final/f`. The attacker is assumed to control directory entries in or
above the workspace; kernel or root-level attacks are out of scope.

**Directory traversal guarantees.** On a supported platform:

- Every directory component of the source path is opened from `/` using
  `dir_fd` + `O_NOFOLLOW|O_DIRECTORY`, so each component is pinned to an
  already-open descriptor. A component swapped for a symlink later cannot
  redirect the walk.
- The final file is opened with `O_NOFOLLOW`, verified with `fstat` as a
  regular file, and checked with `os.path.samestat` against the preceding
  `lstat`. The file is read twice and its size/mtime/ctime/inode are re-checked
  around both reads. A symlink target is never read.
- `_scan_tree` rejects symlinks, special files and unsupported objects; the
  copy verifies the source tree hash before/after and the copied tree hash.
- Destination directories and files are created relative to a pinned
  destination fd with `O_NOFOLLOW`/`O_EXCL`; a destination component swapped for
  a symlink cannot redirect writes.
- A failed snapshot removes only the destination directory created by that
  invocation, and only while the path still identifies the same inode. A
  pre-existing or swapped-in destination is never recursively deleted.
- Restore copies to a temporary payload, re-hashes that payload and compares it
  with the verified snapshot hash before any rename, then moves an existing
  target to a backup. Final rename and rollback use `os.rename` with
  `src_dir_fd`/`dst_dir_fd` against a pinned parent; a parent-path swap cannot
  redirect them.
- File modes and directory modes are applied through descriptors
  (`fchmod`), not through a re-opened target path.
- The code fails closed (`UnsafePath`) when the platform lacks `O_NOFOLLOW`,
  `O_DIRECTORY`, or `dir_fd` support for `open`/`lstat`/`rename`.

**Hard-link policy.** Hard links are treated as ordinary regular files. Their
content is read and copied as independent files; link identity is not
preserved. An outside inode hard-linked into the tree is considered in-scope
workspace content, because external linkage cannot be determined from the path.
Snapshot/restore never writes through a source inode, and backup deletion only
unlinks names, so other links to an outside inode keep its content.

**Mount-point policy.** Mount points are traversed as ordinary directories.
CassetteAgent does not claim mount containment: a same-device bind mount is
indistinguishable from a normal directory, and mount privileges imply a
privileged attacker outside the threat model. A real bind-mount regression test
runs where the platform permits it and is skipped otherwise.

**Platform limitations.** The strong traversal guarantee requires a
POSIX-like platform with descriptor-relative `open`/`lstat`/`rename` (Linux and
other Unix systems). It does not use `openat2`/`RESOLVE_BENEATH`,
mount-namespace containment, mandatory locks, or directory `fsync`.

**Same-owner mutation model.** An unprivileged process cannot set `ctime`, and
any write changes it, so an attempt to restore size/mtime after modifying
content is still caught by the `ctime_ns` re-check at the next comparison. This
reduces the window but is not a proof: a coordinated attacker can stop before
the final check, and there is no mandatory lock or immutable-file guarantee.
The double read plus source-tree before/after hash detects inconsistency, not
every possible interleaving.

**Remaining known risks.** This is not a proof of full race-freedom:

- The same-owner in-place mutation window described above is reduced, not
  eliminated.
- A directory component replaced by a different *real* directory (rename, not
  a symlink) is not blocked by `O_NOFOLLOW`. The source hash before/after copy
  detects the inconsistency and removes the partial destination, but outside
  content may be read (and temporarily copied) before that check.
- Mount points and bind mounts are traversed if the attacker has mount
  privileges.
- Temporary and backup name cleanup is identity-verified but path-based. If a
  parent is swapped, CassetteAgent deliberately leaves its own temporary/backup
  tree behind rather than risk deleting unrelated data.
- The initial tree scan is path-based; discovery races fail through hash
  mismatch rather than by proving a stable source tree.
- Restore's payload re-hash closes the window between snapshot verification and
  copy, but it is not a post-rename guarantee: mutations after the final rename
  or adversarial writes that preserve all checked metadata are not eliminated.

## Related references

- [`../README.md`](../README.md) — installation, verified scope and safety.
- [`WAL.md`](WAL.md) — WAL schema and event format.
- `cassetteagent/fork.py`, `cassetteagent/live_fork.py` and
  `cassetteagent/native_live_fork_mitm.py` — implementation entry points.
