"""Small GitHub REST client on urllib."""
import json
import urllib.error
import urllib.request


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


def api_call(api_url: str, method: str, path: str, authorization: str, body=None, timeout: float = 15):
    data = None if body is None else json.dumps(body).encode()
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": authorization,
        "User-Agent": "pr-triage-bot",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(api_url.rstrip("/") + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as err:
        raise GitHubError(err.code, err.read()[:300].decode("utf-8", "replace")) from None
    return json.loads(raw) if raw else None


class GitHub:
    """API client for one installation (or one token)."""

    def __init__(self, api_url: str, token_fn):
        self.api_url = api_url
        self._token_fn = token_fn

    def call(self, method: str, path: str, body=None):
        return api_call(self.api_url, method, path, "Bearer " + self._token_fn(), body)

    def get(self, path: str):
        return self.call("GET", path)

    def pages(self, path: str, key: str | None = None, max_pages: int = 10) -> tuple[list, bool]:
        """Fetch up to max_pages pages of 100. Returns (items, truncated)."""
        sep = "&" if "?" in path else "?"
        items: list = []
        for page in range(1, max_pages + 1):
            batch = self.get(f"{path}{sep}per_page=100&page={page}")
            batch = batch[key] if key else batch
            items += batch
            if len(batch) < 100:
                return items, False
        return items, True
