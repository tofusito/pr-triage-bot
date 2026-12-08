"""CODEOWNERS parsing. The last matching rule wins, as on GitHub."""
import re
from functools import lru_cache


@lru_cache(maxsize=1024)
def compile_pattern(pattern: str) -> re.Pattern:
    """Turn a CODEOWNERS/gitignore-style pattern into a regex for repo-relative paths.

    - A pattern with no slash (other than a trailing one) matches at any depth.
    - A leading or middle slash anchors it to the repository root.
    - A trailing slash matches everything inside that directory.
    - `*` stays inside one path segment, `**` crosses segments.
    - `dir/*` matches files directly in `dir`, not deeper.
    """
    dir_only = pattern.endswith("/")
    body = pattern.strip("/")
    anchored = pattern.startswith("/") or "/" in body
    out, i = [], 0
    while i < len(body):
        if body.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif body.startswith("**", i):
            out.append(".*")
            i += 2
        elif body[i] == "*":
            out.append("[^/]*")
            i += 1
        elif body[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(body[i]))
            i += 1
    if dir_only:
        tail = "/.*"
    elif body.endswith("/*"):
        tail = ""
    else:
        tail = "(?:/.*)?"
    return re.compile(("^" if anchored else "^(?:.*/)?") + "".join(out) + tail + "$")


def parse(text: str) -> list[tuple[re.Pattern, tuple[str, ...]]]:
    rules = []
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        pattern, *owners = line.split()
        if pattern.startswith("\\#"):
            pattern = pattern[1:]
        rules.append((compile_pattern(pattern), tuple(o for o in owners if "@" in o)))
    return rules


def owners_for(rules, paths) -> list[str]:
    """Owners of the given paths, in first-seen order, without duplicates."""
    found: list[str] = []
    for path in paths:
        for regex, owners in reversed(rules):
            if regex.match(path):
                found += [o for o in owners if o not in found]
                break
    return found
