# Code Review Guidelines

Short, repo-specific review checklist for `tofusito/pr-triage-bot`. Focus on auto-approve safety, webhook/auth security, and stdlib-only invariants rather than style nits.

## Always block on

- **Auto-approve safety regressions (`prtriage/rules.py`, `prtriage/triage.py`):** approving draft PRs, PRs touching `SENSITIVE` paths (including hidden folders and AI agent instruction files), PRs without green CI, PRs where the head commit moved, or dependency bumps that are not verified minor/patch bumps by `TRUSTED_BUMP_AUTHORS` (`web-flow`, verified commits, manifest/lock files only).
- **Webhook or auth regressions (`prtriage/server.py`, `prtriage/appauth.py`, `prtriage/github.py`):** weakening HMAC SHA-256 constant-time signature checks (`WEBHOOK_SECRET`), allowing duplicate delivery replay, logging secrets/private keys, or changing fail-safe defaults (`DRY_RUN` must default to on; typos must keep `DRY_RUN` on and `AUTO_APPROVE` off).
- **Untrusted input injection:** unescaped file paths, PR titles, or package names in Markdown tables (`code_span` escaping backticks and `|`) or Slack payloads.
- **Trust-boundary breaks:** reading `CODEOWNERS` from the PR head branch instead of the base branch, or adding third-party runtime dependencies (must stay Python 3.10+ standard library only).
- **Failing tests:** `python3 -m unittest -v` (rules, `CODEOWNERS`, triage flow, HTTP webhook server, RS256 signer).

## Repo-specific checks

- Renamed files are checked under both old and new paths; sensitive path matching remains case-insensitive.
- Stale approval dismissal still runs whenever a PR stops being trivial, CI becomes pending/red, or the PR becomes a draft.
- Single-worker event serialization, `ALLOWED_REPOS`, and `MAX_TRIAGES_PER_REPO_PER_HOUR` rate limits remain intact.
- Truncation guards stay intact (> 300 files never treated as trivial; > 300 check runs treat CI as pending).

## Ignore / do not flag

- The documented non-constant-time RSA signing trade-off in `prtriage/appauth.py` (explicitly accepted in `README.md` to stay dependency-free).
- Suggestions to add external packages (`requests`, `cryptography`, `pytest`).
- Minor formatting, docstring style, or pre-existing code outside the PR diff.
