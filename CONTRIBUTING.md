# Contributing

## Requirements

- Python >= 3.11
- `pip install -e '.[proxy,dev]'` for the proxy and test extras

## Run the tests

```bash
python3 -m unittest discover -s tests -t .
```

The proxy smoke test needs `mitmdump` (and `openssl` or Python
`cryptography` for its dummy certificate):

```bash
bash smoke.sh
```

The cross-platform matrix workflow is informational and may allow failures on
unsupported platforms; see the README Platforms table.

## Branches and pull requests

- Do not push directly to `main`.
- Use a descriptive branch, for example `fix/replay-timeout`,
  `docs/providers`, or `overnight/big-1`.
- Open a pull request against `main` and let CI run.

## Testing with your own provider API key

CassetteAgent is provider-agnostic and stores no provider key of its own.
If you test it with your own key, follow the
[provider guide](docs/PROVIDERS.md): put the key only in a request header
(bodies and URL query strings are recorded as-is), never commit or share
`.wal` files, and report results with the "Provider / API-key test
report" issue template using sanitized output only.

## Changes

- Add a regression test for every bug fix.
- Do not remove tests or weaken existing assertions.
- Keep platform-specific skips explicit with a reason.
- Never commit `.wal` files, reports, API keys or other secrets.
- Keep changes focused; avoid speculative refactoring.

## Style

Follow the surrounding code style. CassetteAgent uses the standard library test
runner (`unittest`), not pytest-specific features.
