"""Settings from environment variables. See .env.example for the full list."""
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from .rules import LEVELS, Rules
from .appauth import AppAuth, TokenAuth, load_private_key


def _bool(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _csv(value: str | None, default: tuple) -> tuple:
    if value is None or not value.strip():
        return default
    return tuple(item.strip() for item in value.split(",") if item.strip())


@dataclass(frozen=True, repr=False)
class Config:
    api_url: str = "https://api.github.com"
    webhook_secret: str = ""
    app_id: str = ""
    private_key: str = ""
    token: str = ""
    dry_run: bool = True
    slack_webhook_url: str = ""
    slack_min_risk: str = "medium"
    max_triages_per_repo_per_hour: int = 30
    allowed_repos: tuple = ()
    host: str = "127.0.0.1"
    port: int = 8080
    rules: Rules = field(default_factory=Rules)

    def __repr__(self) -> str:  # never print secrets
        return f"Config(app_id={self.app_id!r}, dry_run={self.dry_run}, port={self.port})"

    @classmethod
    def from_env(cls, env=None) -> "Config":
        env = os.environ if env is None else env
        key = env.get("GITHUB_APP_PRIVATE_KEY", "")
        if not key and env.get("GITHUB_APP_PRIVATE_KEY_PATH"):
            key = Path(env["GITHUB_APP_PRIVATE_KEY_PATH"]).read_text()
        slack = env.get("SLACK_WEBHOOK_URL", "").strip()
        if slack and not slack.startswith("https://"):
            raise ValueError("SLACK_WEBHOOK_URL must start with https://")
        slack_min = env.get("SLACK_MIN_RISK", "medium").strip().lower()
        if slack_min not in LEVELS:
            raise ValueError(f"SLACK_MIN_RISK must be one of {', '.join(LEVELS)}")
        base = Rules()
        return cls(
            api_url=env.get("GITHUB_API_URL", cls.api_url),
            webhook_secret=env.get("WEBHOOK_SECRET", ""),
            app_id=env.get("GITHUB_APP_ID", "").strip(),
            private_key=key,
            token=env.get("GITHUB_TOKEN", "").strip(),
            # Only an explicit "false" turns dry run off; a typo keeps it on.
            dry_run=env.get("DRY_RUN", "").strip().lower() not in ("0", "false", "no", "off"),
            slack_webhook_url=slack,
            slack_min_risk=slack_min,
            max_triages_per_repo_per_hour=int(env.get("MAX_TRIAGES_PER_REPO_PER_HOUR", "30")),
            allowed_repos=tuple(r.lower() for r in _csv(env.get("ALLOWED_REPOS"), ())),
            host=env.get("HOST", cls.host),
            port=int(env.get("PORT", "8080")),
            rules=replace(
                base,
                sensitive=_csv(env.get("SENSITIVE_PATHS"), base.sensitive),
                docs=_csv(env.get("DOCS_PATHS"), base.docs),
                tests=_csv(env.get("TEST_PATHS"), base.tests),
                trusted_bump_authors=_csv(env.get("TRUSTED_BUMP_AUTHORS"), base.trusted_bump_authors),
                auto_approve=_bool(env.get("AUTO_APPROVE"), True),
            ),
        )

    def make_auth(self):
        if self.app_id and self.private_key:
            return AppAuth(self.app_id, load_private_key(self.private_key), self.api_url)
        if self.token:
            return TokenAuth(self.token, self.api_url)
        raise ValueError("Set GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY(_PATH), or GITHUB_TOKEN for local tests")
