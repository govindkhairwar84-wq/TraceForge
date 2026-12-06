# WAL schema — version 1

Append-only **JSON Lines**. File extension `.wal`. One self-contained JSON object per line.

This is the foundation for every other component (recording, replay, time-travel forking,
circuit breaker, ddmin shrinker, CI export). Keep it **language-agnostic** and **versioned**.

## Guarantees

- **Append-only**: records are only ever appended; never rewritten in place.
- **Write-ahead / request-first**: the `request` line is written and flushed *before* the call is sent.
- **Response-later**: the `response` line is appended *after* the call completes, linked to its
  request by `parent_seq`. A request may have **no** response line (crash, pending, or error-only).
- **Durability**: each line ends with `\n`; writer does `flush()` + `os.fsync()` after every line.
- **Crash tolerance**: a partially written trailing line may be ignored by readers; earlier lines stay valid. On reopen, a complete trailing JSON record that lost only its final newline is preserved (the newline is restored); a trailing line that is not a schema-valid WAL record is truncated before appending. Earlier records are never modified.
- **Ordering**: `seq` is a monotonic integer starting at `0`, assigned by the writer. `response.seq > response.parent_seq`.
- **Blank lines**: readers skip empty lines.
- **Versioning**: every line carries `"v": 1`. Readers reject unknown versions. New fields are added
  additively; `v` is bumped only on breaking changes.

## Common fields (every line)

| field    | type            | notes                                                        |
|----------|-----------------|--------------------------------------------------------------|
| `v`      | integer         | schema version, always `1` here                               |
| `seq`    | integer         | monotonic, `>= 0`, assigned by writer                         |
| `ts`     | string          | ISO-8601 UTC, e.g. `2026-12-01T00:00:00.000000Z`              |
| `run_id` | string          | non-empty; one agent run                                      |
| `kind`   | string          | `"llm"` \| `"tool"` \| `"http"`                              |
| `phase`  | string          | `"request"` \| `"response"`                                   |
| `step`   | integer \| null | agent step index, if known                                    |

## `kind`

- `llm`: call to an LLM API (chat/messages/completions/embeddings, incl. streaming transports)
- `tool`: tool call executed by the agent harness
- `http`: any other outbound HTTP/API call made by the agent

## `request` line (`phase: "request"`)

```json
{
  "v": 1,
  "seq": 0,
  "ts": "2026-12-01T00:00:00.000000Z",
  "run_id": "9f3c...",
  "kind": "llm",
  "phase": "request",
  "step": 3,
  "request": {
    "method": "POST",
    "url": "https://api.anthropic.com/v1/messages",
    "headers": {"content-type": "application/json"},
    "body": "{\"messages\":[]}",
    "body_encoding": "utf-8",
    "body_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
  }
}
```

`request` fields:

| field           | type            | notes                                              |
|-----------------|-----------------|----------------------------------------------------|
| `method`        | string          | non-empty; HTTP method (`POST`, `GET`, ...)        |
| `url`           | string          | non-empty; full URL                                |
| `headers`       | object          | `string -> string`; multi-value joined with `, `   |
| `body`          | string \| null  | see `body_encoding`; `null` if no body             |
| `body_encoding` | string          | `"utf-8"` \| `"base64"` (binary bodies)            |
| `body_sha256`   | string \| null  | hex SHA-256 of **raw** body bytes; for matching     |

## `response` line (`phase: "response"`)

```json
{
  "v": 1,
  "seq": 1,
  "ts": "2026-12-01T00:00:01.000000Z",
  "run_id": "9f3c...",
  "kind": "llm",
  "phase": "response",
  "step": 3,
  "parent_seq": 0,
  "response": {
    "status": 200,
    "headers": {"content-type": "application/json"},
    "body": "{\"ok\":true}",
    "body_encoding": "utf-8",
    "body_sha256": "..."
  },
  "duration_ms": 123.0,
  "error": null
}
```

| field         | type            | notes                                                       |
|---------------|-----------------|-------------------------------------------------------------|
| `parent_seq`  | integer         | `seq` of the `request` line; must already exist (request-first)|
| `response`    | object \| null  | `null` when the call failed before any response             |
| `duration_ms` | number \| null  | wall-clock milliseconds for the call                        |
| `error`       | object \| null  | `{ "type": string, "message": string }` or `null`           |

`response` object: `status` (integer \| null), `headers`, `body`, `body_encoding`, `body_sha256`
(same rules as request body).

## Replay matching key

A recorded request is matched for offline replay by:

```
match_key = method.upper() + " " + url + " " + (body_sha256 or "")
```

Requests are replayed in `seq` order; repeated identical keys replay in recorded order.

## Reader rules

- strict JSON per line; unknown `v` → error; unknown `kind`/`phase` → error
- required fields must be present and non-empty (`seq`, `ts`, `run_id`, `kind`, `phase`, `request.method`, `request.url`, `parent_seq`)
- orphan `response` (no preceding matching `request`) → error
- `response.seq` must be greater than its `parent_seq`; a response must match its request's
  `run_id` and `kind` → otherwise error
- duplicate `seq`, or second `response` for the same `parent_seq` → error
- a `request` with no matching `response` is allowed (paired with `null`)

## Schema evolution

Add new optional fields freely (readers ignore unknown fields). Bump `v` only for breaking changes;
readers reject versions they do not understand rather than guessing.
