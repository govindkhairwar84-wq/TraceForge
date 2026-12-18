# Contributing

Thanks for helping improve CassetteAgent. This guide covers setup,
testing, and the safety rules that apply to every change.

## Repository layout

```
cassetteagent/   Core library (WAL, proxy, replay, fork, shrink, dashboard)
tests/           unittest suite (stdlib runner; pytest also works)
docs/            WAL.md, PROVIDERS.md, C2-FORKING.md
examples/        Smoke helpers (no external calls)
android-demo/    Chaquopy Android prototype (see android-demo/README.md)
.github/         Workflows, issue/PR templates, Dependabot
```

## Development setup

- Python >= 3.11 (3.13 recommended)
- `pip install -e '.[proxy,dev]'` for the proxy and test extras
- Android demo additionally needs JDK 17, Android SDK 34 and
  Gradle 8.7 — see `android-demo/README.md`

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

## Pull request checklist

- [ ] Tests added/updated and the full suite passes locally
- [ ] No `.wal` files, reports, API keys or other secrets included
- [ ] Redaction behavior (if touched) covered by a test
- [ ] Docs updated (`README.md` / `docs/` / `CHANGELOG.md`) when behavior changes
- [ ] Platform-specific skips carry an explicit reason

## Releases

- Library: bump `version` in `pyproject.toml`, update `CHANGELOG.md`,
  cut a GitHub release — `publish.yml` publishes to PyPI via Trusted
  Publishing (no stored token).
- Android: bump `versionCode`/`versionName` in
  `android-demo/app/build.gradle`, then push a `v*` tag — the Android
  workflow builds debug + release APKs and attaches them to the release.
