"""Risk score and auto-approve decision. Pure functions: no network, no clock."""
import re
from dataclasses import dataclass

from .codeowners import compile_pattern

LEVELS = ("low", "medium", "high")

SENSITIVE = ("auth/", "security/", "*secret*", "*password*", "*crypto*", "migrations/", "*.sql",
             ".github/workflows/", "Dockerfile", "docker-compose*.yml", "*.tf", ".env*", "CODEOWNERS",
             # Files that steer AI coding agents or repo automation. They look like docs, but a
             # change can inject instructions, so they never count as documentation.
             ".github/", "AGENTS.md", "AGENT.md", "CLAUDE.md", "GEMINI.md", "CONVENTIONS.md",
             "*copilot-instructions*", ".cursor/", ".cursorrules", ".claude/", ".windsurf/", ".windsurfrules",
             ".clinerules", ".roo/", ".kiro/", ".junie/", ".gemini/", "SECURITY.md")
DOCS = ("*.md", "*.rst", "*.adoc", "LICENSE", "LICENSE.txt", "CHANGELOG", "AUTHORS")  # file types, not folders
TESTS = ("test/", "tests/", "__tests__/", "spec/", "test_*.py", "*_test.py", "*_test.go", "*.test.*", "*.spec.*")
MANIFESTS = ("package.json", "requirements*.txt", "pyproject.toml", "Pipfile", "go.mod", "Cargo.toml",
             "Gemfile", "composer.json", "pom.xml", "build.gradle", "build.gradle.kts", "*.csproj")
LOCKFILES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock", "Pipfile.lock",
             "go.sum", "Cargo.lock", "Gemfile.lock", "composer.lock")

SIZE_STEPS = ((50, 0), (200, 10), (500, 20), (1000, 30))
CI_POINTS = {"success": 0, "pending": 10, "none": 10, "failure": 25}
BUMP_TITLE = re.compile(r"\bbump (?P<name>\S+) from v?(?P<old>\d[\w.+-]*) to v?(?P<new>\d[\w.+-]*)", re.I)
VERSION = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?")  # plain releases only, no -rc etc.


@dataclass(frozen=True)
class Rules:
    sensitive: tuple = SENSITIVE
    docs: tuple = DOCS
    tests: tuple = TESTS
    manifests: tuple = MANIFESTS
    lockfiles: tuple = LOCKFILES
    trusted_bump_authors: tuple = ("dependabot[bot]",)
    auto_approve: bool = True


@dataclass(frozen=True)
class FileChange:
    path: str
    additions: int = 0
    deletions: int = 0
    old_path: str | None = None  # set for renames

    def paths(self) -> tuple[str, ...]:
        return (self.path, self.old_path) if self.old_path else (self.path,)


@dataclass(frozen=True)
class Commit:
    author: str  # GitHub login linked to the commit, "" if none
    committer: str
    verified: bool


@dataclass(frozen=True)
class PullFacts:
    title: str
    author: str
    files: tuple[FileChange, ...]
    ci: str = "none"  # success | failure | pending | none
    draft: bool = False
    files_truncated: bool = False
    commits: tuple[Commit, ...] = ()


@dataclass(frozen=True)
class Signal:
    name: str
    detail: str
    points: int


@dataclass(frozen=True)
class Assessment:
    score: int
    level: str
    signals: tuple[Signal, ...]
    kind: str | None  # "docs" or "dependency" when the PR is trivial
    approve: bool
    reason: str


def matches(path: str, patterns, fold_case: bool = False) -> bool:
    if fold_case:  # lower both sides, so "CLAUDE.md" also catches "claude.md" on case-insensitive disks
        path, patterns = path.lower(), [p.lower() for p in patterns]
    return any(compile_pattern(p).match(path) for p in patterns)


def is_hidden(path: str) -> bool:
    """Any dot-folder or dot-file. Tools keep their config there, so it is never plain documentation."""
    return any(part.startswith(".") for part in path.split("/"))


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def code_span(text: str) -> str:
    """Show untrusted text (paths, names) as inline code so it cannot mention, format or split a table cell."""
    clean = "".join(ch if ch.isprintable() else "?" for ch in text)
    return "`" + clean.replace("`", "'").replace("|", "\\|") + "`"


def bump_kind(old: str, new: str) -> str:
    if not (VERSION.fullmatch(old) and VERSION.fullmatch(new)):
        return "pre-release or unusual"
    o = tuple(int(g or 0) for g in VERSION.fullmatch(old).groups())
    n = tuple(int(g or 0) for g in VERSION.fullmatch(new).groups())
    if n <= o:
        return "downgrade"
    # Under semver, 0.x minor and 0.0.x patch releases may break things.
    if n[0] != o[0] or (n[0] == 0 and n[1] != o[1]) or (n[:2] == (0, 0) and n[2] != o[2]):
        return "major"
    return "minor" if n[1] != o[1] else "patch"


def made_by_trusted_bot(facts: PullFacts, r: Rules) -> bool:
    """Every commit authored by a trusted bot and created and signed by GitHub itself.

    An author can be faked locally, but a verified commit with GitHub ("web-flow")
    as committer cannot, so a human pushing to a bot branch breaks this.
    """
    trusted = {a.lower() for a in r.trusted_bump_authors}
    return facts.author.lower() in trusted and bool(facts.commits) and all(
        c.author.lower() in trusted and c.committer == "web-flow" and c.verified for c in facts.commits)


def classify(facts: PullFacts, r: Rules) -> tuple[str | None, str]:
    """Return ("docs" | "dependency", why) for trivial PRs, or (None, why not)."""
    paths = [p for f in facts.files for p in f.paths()]
    if not paths:
        return None, "no files changed"
    if facts.files_truncated:
        return None, "too many files to check"
    if any(matches(p, r.sensitive, fold_case=True) for p in paths):
        return None, "touches sensitive files"
    if all(matches(p, r.docs) and not is_hidden(p) for p in paths):
        return "docs", "documentation only"
    bump = BUMP_TITLE.search(facts.title)
    if bump and all(matches(p, r.manifests + r.lockfiles) for p in paths):
        name = code_span(bump["name"])
        if not made_by_trusted_bot(facts, r):
            return None, "dependency bump not opened and committed only by a bot in TRUSTED_BUMP_AUTHORS"
        kind = bump_kind(bump["old"], bump["new"])
        if kind in ("minor", "patch"):
            return "dependency", f"{kind} bump of {name} ({bump['old']} to {bump['new']})"
        return None, f"{kind} version change of {name}"
    return None, "not docs-only or a minor/patch dependency bump"


def assess(facts: PullFacts, r: Rules = Rules()) -> Assessment:
    signals = []

    counted = [f for f in facts.files if not matches(f.path, r.lockfiles)]
    lines = sum(f.additions + f.deletions for f in counted)
    points = next((p for limit, p in SIZE_STEPS if lines <= limit), 40)
    detail = f"{plural(lines, 'line')} in {plural(len(facts.files), 'file')}"
    if len(counted) < len(facts.files):
        detail += " (lock files not counted)"
    if len(facts.files) > 30 or facts.files_truncated:
        points += 10
        detail += ", many files"
    signals.append(Signal("Size", detail, points))

    sensitive = sorted({p for f in facts.files for p in f.paths() if matches(p, r.sensitive, fold_case=True)})
    shown = ", ".join(code_span(p) for p in sensitive[:5]) + (f" and {len(sensitive) - 5} more" if len(sensitive) > 5 else "")
    signals.append(Signal("Sensitive files", shown or "none", 25 if sensitive else 0))

    tests = [f for f in facts.files if matches(f.path, r.tests)]
    code = [f for f in facts.files if not matches(f.path, r.docs + r.tests + r.manifests + r.lockfiles)]
    if tests:
        signals.append(Signal("Tests", f"{plural(len(tests), 'test file')} changed", 0))
    elif code:
        signals.append(Signal("Tests", "code changed, no test changes", 15))
    else:
        signals.append(Signal("Tests", "no code changes", 0))

    signals.append(Signal("CI", facts.ci, CI_POINTS.get(facts.ci, 10)))

    score = min(100, sum(s.points for s in signals))
    level = "high" if score >= 50 else "medium" if score >= 25 else "low"
    kind, why = classify(facts, r)
    approve, reason = _approval(facts, r, kind, why)
    return Assessment(score, level, tuple(signals), kind, approve, reason)


def _approval(facts: PullFacts, r: Rules, kind: str | None, why: str) -> tuple[bool, str]:
    if not r.auto_approve:
        return False, "auto-approve is turned off"
    if kind is None:
        return False, why
    if facts.draft:
        return False, f"{why}, but the PR is a draft"
    if facts.ci != "success":
        return False, f"{why}, but CI is {facts.ci} (needs green CI)"
    return True, f"{why} with green CI"
