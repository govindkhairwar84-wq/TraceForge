# Examples

Small, offline helpers used by the smoke test. No external API is
called and no real credentials are needed.

| File | What it does |
|---|---|
| `smoke_server.py` | Local dummy HTTP/HTTPS server (`/nonstream`, `/stream`) for `smoke.sh` |
| `smoke_check.py` | Asserts core WAL invariants on a recorded file (no network) |

Run the full smoke flow from the repo root:

```bash
bash smoke.sh
```

For a 30-second offline demo (record → inspect → report →
replay-check) see the README's "See it in action" section.
