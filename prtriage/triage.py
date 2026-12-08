"""Collect facts about a PR, decide what to do, and do it unless this is a dry run.

The bot only comments, requests reviews and approves. It never merges, never
pushes and never changes branch protection, so protection rules stay in charge.
"""
import base64
import json
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import codeowners, rules
from .github import GitHub, GitHubError

log = logging.getLogger("prtriage")

MARKER = "<!-- pr-triage-bot"
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
FAILED = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
MAX_REVIEWERS = 10


class Skipped(Exception):
    """An action was not taken on purpose."""


@dataclass(frozen=True)
class Plan:
    repo: str
    number: int
    url: str
    title: str
    head_sha: str
    assessment: rules.Assessment
    users: tuple[str, ...]
    teams: tuple[str, ...]
    comment: str


def ci_state(gh: GitHub, repo: str, sha: str) -> str:
    runs, truncated = gh.pages(f"/repos/{repo}/commits/{sha}/check-runs", key="check_runs", max_pages=3)
    states = ["pending"] if truncated else []  # unseen runs: never call it green
    for run in runs:
        if run["status"] != "completed" or run["conclusion"] == "stale":
            states.append("pending")
        else:
            states.append("failure" if run["conclusion"] in FAILED else "success")
    for status in gh.get(f"/repos/{repo}/commits/{sha}/status").get("statuses", []):
        states.append("failure" if status["state"] == "error" else status["state"])
    if not states:
        return "none"
    return next((s for s in ("failure", "pending") if s in states), "success")


def read_codeowners(gh: GitHub, repo: str, ref: str) -> str:
    """CODEOWNERS from the base branch, so a PR cannot choose its own reviewers."""
    for path in CODEOWNERS_PATHS:
        try:
            data = gh.get(f"/repos/{repo}/contents/{path}?ref={urllib.parse.quote(ref, safe='')}")
        except GitHubError as err:
            if err.status == 404:
                continue
            raise
        return base64.b64decode(data["content"]).decode("utf-8", "replace")
    return ""


def collect(gh: GitHub, repo: str, number: int) -> tuple[dict, rules.PullFacts]:
    pr = gh.get(f"/repos/{repo}/pulls/{number}")
    files, truncated = gh.pages(f"/repos/{repo}/pulls/{number}/files", max_pages=3)
    commits, commits_cut = gh.pages(f"/repos/{repo}/pulls/{number}/commits", max_pages=3)
    facts = rules.PullFacts(
        title=pr["title"],
        author=pr["user"]["login"],
        draft=bool(pr.get("draft")),
        files=tuple(rules.FileChange(f["filename"], f["additions"], f["deletions"], f.get("previous_filename"))
                    for f in files),
        files_truncated=truncated or pr.get("changed_files", 0) > len(files),
        ci=ci_state(gh, repo, pr["head"]["sha"]),
        commits=tuple(rules.Commit((c.get("author") or {}).get("login", ""), (c.get("committer") or {}).get("login", ""),
                                   bool(c["commit"].get("verification", {}).get("verified")))
                      for c in ([] if commits_cut else commits)),  # an incomplete list is never trusted
    )
    return pr, facts


def pick_reviewers(owners: list[str], pr: dict, reviews: list) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split CODEOWNERS entries into users and team slugs.

    Skips the author, people already asked or who already reviewed, emails and other orgs.
    """
    author = pr["user"]["login"].lower()
    org = pr["base"]["repo"]["owner"]["login"].lower()
    asked = {u["login"].lower() for u in pr.get("requested_reviewers", [])}
    asked |= {r["user"]["login"].lower() for r in reviews if r.get("user")}
    asked |= {t["slug"].lower() for t in pr.get("requested_teams", [])}
    users, teams = [], []
    for owner in owners:
        if not owner.startswith("@"):
            continue  # email addresses cannot be requested through the API
        name = owner[1:]
        if "/" in name:
            team_org, slug = name.split("/", 1)
            if team_org.lower() == org and slug.lower() not in asked:
                teams.append(slug)
        elif name.lower() not in (author, *asked):
            users.append(name)
    return tuple(users[:MAX_REVIEWERS]), tuple(teams[:MAX_REVIEWERS - len(users[:MAX_REVIEWERS])])


def render_comment(a: rules.Assessment, users, teams, org: str, head_sha: str) -> str:
    rows = "\n".join(f"| {s.name} | {s.detail} | +{s.points} |" for s in a.signals)
    names = [f"@{u}" for u in users] + [f"@{org}/{t}" for t in teams]
    reviewers = ", ".join(rules.code_span(n) for n in names) or "none to request"
    approve = f"yes, {a.reason}" if a.approve else f"no, {a.reason}"
    return (
        f"{MARKER} level={a.level} -->\n"
        f"### PR triage: {a.level} risk ({a.score}/100)\n\n"
        "| Signal | Finding | Points |\n| --- | --- | --- |\n"
        f"{rows}\n\n"
        f"**Reviewers from CODEOWNERS:** {reviewers}\n\n"
        f"**Auto-approve:** {approve}\n\n"
        f"<sub>Checked commit {head_sha[:7]}. This bot never merges and never changes branch protection.</sub>\n"
    )


def build_plan(repo: str, pr: dict, facts: rules.PullFacts, owners_text: str, r: rules.Rules, reviews: list) -> Plan:
    assessment = rules.assess(facts, r)
    paths = [p for f in facts.files for p in f.paths()]
    users, teams = pick_reviewers(codeowners.owners_for(codeowners.parse(owners_text), paths), pr, reviews)
    org = pr["base"]["repo"]["owner"]["login"]
    return Plan(repo, pr["number"], pr["html_url"], pr["title"], pr["head"]["sha"], assessment, users, teams,
                render_comment(assessment, users, teams, org, pr["head"]["sha"]))


def slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def post_slack(url: str, plan: Plan) -> None:
    a = plan.assessment
    text = (f"PR triage: *{a.level} risk* ({a.score}/100) "
            f"<{plan.url}|{slack_escape(plan.repo)}#{plan.number}> {slack_escape(plan.title)}")
    request = urllib.request.Request(url, data=json.dumps({"text": text}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    urllib.request.urlopen(request, timeout=10).close()


def _approve(gh: GitHub, plan: Plan) -> None:
    head = gh.get(f"/repos/{plan.repo}/pulls/{plan.number}")["head"]["sha"]
    if head != plan.head_sha:
        raise Skipped("new commits arrived after the check; the next event will re-check")
    gh.call("POST", f"/repos/{plan.repo}/pulls/{plan.number}/reviews", {
        "commit_id": plan.head_sha,
        "event": "APPROVE",
        "body": f"{MARKER} -->\nAuto-approved by pr-triage-bot: {plan.assessment.reason}.",
    })


def apply(gh: GitHub, plan: Plan, *, login: str, dry_run: bool, reviews: list,
          slack_url: str = "", slack_min: str = "medium") -> list[str]:
    """Carry out the plan. Returns a line per action, prefixed with [dry run] when nothing was changed."""
    actions: list[str] = []

    def act(description: str, fn) -> None:
        if dry_run:
            actions.append(f"[dry run] would {description}")
            return
        try:
            fn()
            actions.append(description)
        except Skipped as why:
            actions.append(f"skipped: {description} ({why})")
        except (GitHubError, OSError) as err:
            actions.append(f"FAILED: {description} ({err})")
            log.warning("%s#%s: could not %s: %s", plan.repo, plan.number, description, err)

    comments, _ = gh.pages(f"/repos/{plan.repo}/issues/{plan.number}/comments")
    mine = next((c for c in comments if c["user"]["login"] == login and c["body"].startswith(MARKER)), None)
    previous = re.match(re.escape(MARKER) + r" level=(\w+)", mine["body"]) if mine else None
    if mine is None:
        act("post the triage comment",
            lambda: gh.call("POST", f"/repos/{plan.repo}/issues/{plan.number}/comments", {"body": plan.comment}))
    elif mine["body"] != plan.comment:
        act("update the triage comment",
            lambda: gh.call("PATCH", f"/repos/{plan.repo}/issues/comments/{mine['id']}", {"body": plan.comment}))

    if plan.users or plan.teams:
        names = ", ".join([*plan.users, *(f"team {t}" for t in plan.teams)])
        act(f"request reviews from {names}",
            lambda: gh.call("POST", f"/repos/{plan.repo}/pulls/{plan.number}/requested_reviewers",
                            {"reviewers": list(plan.users), "team_reviewers": list(plan.teams)}))

    approvals = [r for r in reviews if (r.get("user") or {}).get("login") == login and r["state"] == "APPROVED"]
    if plan.assessment.approve:
        if any(r["commit_id"] == plan.head_sha for r in approvals):
            actions.append("already approved this commit")
        else:
            act("approve the PR", lambda: _approve(gh, plan))
    else:
        # An approval of an earlier, trivial commit must not carry over to new changes.
        for review in approvals:
            act(f"withdraw the earlier approval of commit {review['commit_id'][:7]}",
                lambda review=review: gh.call(
                    "PUT", f"/repos/{plan.repo}/pulls/{plan.number}/reviews/{review['id']}/dismissals",
                    {"message": f"pr-triage-bot: no longer trivial ({plan.assessment.reason}).", "event": "DISMISS"}))

    level = plan.assessment.level
    changed = previous is None or previous.group(1) != level
    if slack_url and changed and rules.LEVELS.index(level) >= rules.LEVELS.index(slack_min):
        act("notify Slack", lambda: post_slack(slack_url, plan))
    return actions


def run(gh: GitHub, repo: str, number: int, cfg, login: str, dry_run: bool) -> tuple[Plan | None, list[str]]:
    pr, facts = collect(gh, repo, number)
    if pr["state"] != "open":
        return None, ["skipped: the PR is not open"]
    reviews, _ = gh.pages(f"/repos/{repo}/pulls/{number}/reviews")
    plan = build_plan(repo, pr, facts, read_codeowners(gh, repo, pr["base"]["ref"]), cfg.rules, reviews)
    return plan, apply(gh, plan, login=login, dry_run=dry_run, reviews=reviews,
                       slack_url=cfg.slack_webhook_url, slack_min=cfg.slack_min_risk)
