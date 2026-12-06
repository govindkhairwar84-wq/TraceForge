# Contributing

## Requirements

- Python >= 3.11
- `pip install -e '.[proxy,dev]'` for the proxy and test extras

## Run the tests

```bash
python3 -m unittest discover -s tests -t .
```

The proxy smoke test needs `mitmdump` and `openssl`:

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

## Changes

- Add a regression test for every bug fix.
- Do not remove tests or weaken existing assertions.
- Keep platform-specific skips explicit with a reason.
- Never commit `.wal` files, reports, API keys or other secrets.
- Keep changes focused; avoid speculative refactoring.

## Style

Follow the surrounding code style. AgentCassette uses the standard library test
runner (`unittest`), not pytest-specific features.
