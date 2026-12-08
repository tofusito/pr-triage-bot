# pr-triage-bot

A GitHub App that triages pull requests. For each PR it:

1. Scores the risk from 0 to 100 (size, sensitive files, tests, CI).
2. Requests reviewers from `CODEOWNERS`.
3. Leaves one summary comment with the score and the reasons, and keeps it up to date.
4. Approves only trivial PRs (docs only, or a minor or patch dependency bump made by a trusted bot) once CI is green, and withdraws its approval if the PR later stops being trivial.
5. Optionally posts to Slack when a PR reaches a risk level.

It never merges, never pushes and never touches branch protection. An approval from the bot is one review like any other: your protection rules decide whether it is enough.

Python 3.10+ standard library only. No packages to install.

## Example comment

```
### PR triage: high risk (50/100)

| Signal          | Finding                         | Points |
| --------------- | ------------------------------- | ------ |
| Size            | 14 lines in 1 file              | +0     |
| Sensitive files | `src/auth/session.py`           | +25    |
| Tests           | code changed, no test changes   | +15    |
| CI              | pending                         | +10    |

Reviewers from CODEOWNERS: `@alice`
Auto-approve: no, touches sensitive files
```

## How the score works

| Signal | Points |
| --- | --- |
| Size (added + deleted lines, lock files not counted) | 0 up to 50, 10 up to 200, 20 up to 500, 30 up to 1000, 40 above; +10 for more than 30 files |
| Sensitive files (auth, security, secrets, migrations, SQL, anything under `.github/`, Docker, Terraform, `.env*`, `CODEOWNERS`, `SECURITY.md`, and AI agent instruction files such as `AGENTS.md`, `AGENT.md`, `CLAUDE.md`, `GEMINI.md`, `CONVENTIONS.md`, Copilot instructions and the config folders of Cursor, Claude, Windsurf, Cline, Roo, Kiro, Junie and Gemini) | +25 |
| Code changed but no test files changed | +15 |
| CI: success / pending or none / failure | 0 / 10 / 25 |

Levels: **low** below 25, **medium** 25 to 49, **high** 50 and above. Renamed files count under both the old and the new path. Sensitive patterns ignore letter case.

## When it approves

All of these must be true:

- `AUTO_APPROVE` is on and the PR is not a draft.
- No file matches the sensitive patterns.
- Either every file is documentation by file type (`*.md`, `*.rst`, `*.adoc`, `LICENSE`, `LICENSE.txt`, `CHANGELOG`, `AUTHORS`; a code file inside a `docs/` folder is not documentation, and AI agent instruction files and anything inside a hidden folder are never documentation because a change there can steer coding agents or tools),
- or it is a dependency bump:
  - the title reads `Bump <name> from <old> to <new>` (Dependabot's format),
  - only manifest and lock files change,
  - the PR was opened by a bot in `TRUSTED_BUMP_AUTHORS`, and every commit is authored by that bot and created and signed by GitHub (committer `web-flow`, verified),
  - the change is minor or patch on plain release numbers (`0.x` minor and `0.0.x` patch changes count as major; pre-releases never pass).
- Every check run and commit status on the head commit is green. No CI at all means no approval.
- The head commit has not moved since the check. The approval is pinned to that commit.

The commit rule matters: anyone can title a PR "Bump x from 1.0.0 to 1.0.1", and anyone with push access can add a commit to a bot's branch. Either way the bot does not approve.

Whenever a check does not end in approval (new changes, CI pending or red, draft, auto-approve off), the bot dismisses its own earlier approvals. Dismissing can fail if branch protection restricts who may dismiss reviews; the bot then logs it and the approval stays.

Treat the commit rule as a second line of defence, not a guarantee: it has not been tested against every way GitHub can create verified commits. Turn on **Dismiss stale pull request approvals when new commits are pushed** in branch protection, which GitHub enforces itself.

## Safety

- **Dry run by default.** The bot reads from GitHub and logs what it would do. Only `DRY_RUN=false` (or `0`, `no`, `off`) turns that off; a typo keeps it on. A typo in `AUTO_APPROVE` turns approvals off.
- **Rate limit.** At most `MAX_TRIAGES_PER_REPO_PER_HOUR` runs per repository; extra events are skipped and logged.
- **Allow list.** `ALLOWED_REPOS` limits the bot to the repositories you name.
- **Signed webhooks only.** Every delivery is checked against `WEBHOOK_SECRET` (HMAC SHA-256, constant-time compare). A delivery ID that was already accepted is ignored; a failed one can be redelivered.
- **CODEOWNERS from the base branch,** so a PR cannot pick its own reviewers. The PR author, people already requested and people who already reviewed are not asked again.
- **Untrusted text stays inert.** File names and package names appear as inline code with `|` escaped, so they cannot mention people or break the table; Slack text is escaped.
- **No secrets in the repo.** Use `.env` (ignored by git) or your platform's secret store. See [`.env.example`](.env.example).

## Set up the GitHub App

1. Create a GitHub App (Settings, Developer settings, GitHub Apps, New GitHub App).
2. Webhook URL: `https://<your-host>/webhook`. Webhook secret: a long random string, also set as `WEBHOOK_SECRET`.
3. Repository permissions:

   | Permission | Access | Why |
   | --- | --- | --- |
   | Pull requests | Read and write | read PRs, comment, request reviewers, approve |
   | Contents | Read | read `CODEOWNERS` |
   | Checks | Read | read check runs |
   | Commit statuses | Read | read commit statuses |
   | Metadata | Read | required by GitHub |

   Team review requests only work for teams that have access to the repository.

4. Subscribe to events: **Pull request**, **Check suite**, **Status**.
5. Generate a private key and save the `.pem` file outside the repo.
6. Install the App on the repositories you want triaged.

## Run it

```sh
cp .env.example .env        # fill in GITHUB_APP_ID, the key path and WEBHOOK_SECRET
set -a; . ./.env; set +a
python3 -m prtriage serve   # listens on HOST:PORT, POST /webhook, GET /healthz
```

With Docker:

```sh
docker build -t pr-triage-bot .
docker run --env-file .env -v "$PWD/github-app.pem:/run/secrets/github-app.pem:ro" -p 8080:8080 pr-triage-bot
```

Put it behind HTTPS (a reverse proxy or a tunnel) so GitHub can reach `/webhook`.

### Triage one PR from the command line

```sh
python3 -m prtriage triage owner/repo 42            # always a dry run: prints the comment and the plan
DRY_RUN=false python3 -m prtriage triage owner/repo 42 --apply
```

For a quick local test without an App, set `GITHUB_TOKEN` instead of the App variables. GitHub does not let an account approve or request a review on its own PR, so those steps fail in token mode on your own PRs; the bot logs the failure and carries on.

## Tests

```sh
python3 -m unittest -v
```

The tests cover the scoring rules, CODEOWNERS matching (GitHub's documented examples), the triage flow against a fake GitHub API, the webhook server over real HTTP, and the RS256 signer. When `openssl` is installed, the JWT signature is also checked by openssl against openssl-generated keys.

## Notes

- GitHub App auth needs an RS256 JWT. To stay dependency-free, `prtriage/appauth.py` signs it with Python's built-in integers (RSA PKCS#1 v1.5, CRT, with a verify-after-sign check). It is not constant-time; it signs a fresh JWT on your own server, so timing exposure is low, but swap in `cryptography` if your threat model needs it.
- Events are handled one at a time by a single worker thread, so two events for the same PR never race on the comment.
- Pull request files are read up to 300; bigger PRs are never treated as trivial. Check runs are read up to 300; if there are more, CI counts as pending.

## License

[MIT](LICENSE)
