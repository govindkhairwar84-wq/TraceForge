## What changed

<!-- One or two sentences. Link issues with #123. -->

## Type

- [ ] Library (`cassetteagent/`)
- [ ] Android demo (`android-demo/`)
- [ ] Docs / CI / tooling

## Safety checklist

- [ ] No `.wal` files, API keys, or secrets in this PR (headers are redacted by the library; bodies are not — never commit WALs)
- [ ] If redaction behavior changed, a test covers the new case
- [ ] Report/export output still never renders header values or error message text

## Tests

<!-- Commands run and results, e.g. `python3 -m unittest discover -s tests` → OK (393 passed) -->

## Notes for reviewers

<!-- Anything reviewers should look at first, known limits, follow-ups. -->
