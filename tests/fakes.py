"""An in-memory stand-in for the GitHub API, enough for the triage flow."""
import base64
import re

from prtriage.github import GitHubError

REPO = "acme/widgets"


def pull(number=7, author="alice", title="Add login rate limit", sha="abc1234def", draft=False, **extra):
    return {
        "number": number, "state": "open", "title": title, "draft": draft, "changed_files": 0,
        "html_url": f"https://github.com/{REPO}/pull/{number}",
        "user": {"login": author}, "head": {"sha": sha}, "base": {"ref": "main", "repo": {"owner": {"login": "acme"}}},
        "requested_reviewers": [], "requested_teams": [], **extra,
    }


class FakeGitHub:
    def __init__(self, pr, files, codeowners="", check_runs=(), statuses=(), comments=(), reviews=(), commits=()):
        pr["changed_files"] = len(files)
        self.pr, self.files, self.codeowners = pr, list(files), codeowners
        self.check_runs, self.statuses = list(check_runs), list(statuses)
        self.comments, self.reviews, self.commits = list(comments), list(reviews), list(commits)
        self.writes: list[tuple[str, str, dict]] = []

    def get(self, path):
        return self.call("GET", path)

    def pages(self, path, key=None, max_pages=10):
        data = self.get(re.sub(r"\?.*", "", path))
        return (data[key] if key else data), False

    def call(self, method, path, body=None):
        n = self.pr["number"]
        if method != "GET":
            self.writes.append((method, path, body))
            return {}
        if path == f"/repos/{REPO}/pulls/{n}":
            return self.pr
        if path == f"/repos/{REPO}/pulls/{n}/files":
            return self.files
        if path == f"/repos/{REPO}/issues/{n}/comments":
            return self.comments
        if path == f"/repos/{REPO}/pulls/{n}/reviews":
            return self.reviews
        if path == f"/repos/{REPO}/pulls/{n}/commits":
            return self.commits
        if path.endswith("/check-runs"):
            return {"check_runs": self.check_runs}
        if path.endswith("/status"):
            return {"statuses": self.statuses}
        if path.startswith(f"/repos/{REPO}/contents/.github/CODEOWNERS?ref=main") and self.codeowners:
            return {"content": base64.b64encode(self.codeowners.encode()).decode()}
        if "/contents/" in path:
            raise GitHubError(404, "Not Found")
        raise AssertionError(f"unexpected GET {path}")


def file(name, additions=1, deletions=0, **extra):
    return {"filename": name, "additions": additions, "deletions": deletions, **extra}


GREEN = [{"status": "completed", "conclusion": "success"}]
