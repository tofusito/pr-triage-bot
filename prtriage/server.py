"""Webhook receiver. Checks the signature, answers fast, and triages in one worker thread."""
import collections
import hashlib
import hmac
import json
import logging
import queue
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import triage
from .github import GitHub

log = logging.getLogger("prtriage")

MAX_BODY = 10 * 1024 * 1024
PR_ACTIONS = {"opened", "reopened", "synchronize", "ready_for_review", "edited"}


@dataclass(frozen=True)
class Job:
    installation: int | None
    repo: str
    number: int | None = None
    sha: str | None = None  # for status events, which do not name the PR


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


def jobs_from_event(event: str, payload: dict) -> list[Job]:
    installation = (payload.get("installation") or {}).get("id")
    repo = (payload.get("repository") or {}).get("full_name")
    if not repo:
        return []
    if event == "pull_request" and payload.get("action") in PR_ACTIONS:
        return [Job(installation, repo, number=payload["pull_request"]["number"])]
    if event == "check_suite" and payload.get("action") == "completed":
        return [Job(installation, repo, number=pr["number"]) for pr in payload["check_suite"].get("pull_requests", [])]
    if event == "status" and payload.get("state") in ("success", "failure", "error"):
        return [Job(installation, repo, sha=payload["sha"])]
    return []


class RateLimiter:
    """At most `limit` events per key in a sliding window."""

    def __init__(self, limit: int, window: float = 3600, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self._hits: dict[str, collections.deque] = collections.defaultdict(collections.deque)

    def allow(self, key: str) -> bool:
        now, hits = self.clock(), self._hits[key]
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True


class Bot:
    def __init__(self, cfg, auth, run=triage.run):
        self.cfg, self.auth, self._run = cfg, auth, run
        self.jobs: queue.Queue = queue.Queue(maxsize=500)
        self.limiter = RateLimiter(cfg.max_triages_per_repo_per_hour)
        self._pending: set[Job] = set()
        self._deliveries: collections.OrderedDict = collections.OrderedDict()
        self._lock = threading.Lock()

    def receive(self, headers: dict, body: bytes) -> tuple[int, str]:
        """Handle one webhook delivery. `headers` keys must be lower case."""
        if not verify_signature(self.cfg.webhook_secret, body, headers.get("x-hub-signature-256")):
            return 401, "bad signature"
        delivery = headers.get("x-github-delivery", "")
        with self._lock:
            if delivery and delivery in self._deliveries:
                return 200, "duplicate delivery"
        status, text = self._accept(headers.get("x-github-event", ""), body)
        if delivery and 200 <= status < 300:  # a failed delivery may be redelivered with the same id
            with self._lock:
                self._deliveries[delivery] = True
                if len(self._deliveries) > 1000:
                    self._deliveries.popitem(last=False)
        return status, text

    def _accept(self, event: str, body: bytes) -> tuple[int, str]:
        if event == "ping":
            return 200, "pong"
        try:
            payload = json.loads(body)
        except ValueError:
            return 400, "body is not JSON"
        queued = 0
        for job in jobs_from_event(event, payload):
            if self.cfg.allowed_repos and job.repo.lower() not in self.cfg.allowed_repos:
                continue
            with self._lock:
                if job in self._pending:
                    continue
                try:
                    self.jobs.put_nowait(job)
                except queue.Full:
                    return 503, "queue full"
                self._pending.add(job)
                queued += 1
        return 202, f"queued {queued}"

    def process(self, job: Job) -> None:
        with self._lock:
            self._pending.discard(job)
        gh = GitHub(self.cfg.api_url, lambda: self.auth.token(job.installation))
        if job.number is not None:
            numbers = [job.number]
        else:
            pulls = gh.get(f"/repos/{job.repo}/commits/{job.sha}/pulls")
            numbers = [p["number"] for p in pulls if p["state"] == "open"]
        for number in numbers:
            if not self.limiter.allow(job.repo):
                log.warning("%s#%s: rate limit of %s triages per hour reached, skipping",
                            job.repo, number, self.cfg.max_triages_per_repo_per_hour)
                continue
            plan, actions = self._run(gh, job.repo, number, self.cfg, self.auth.login(), dry_run=self.cfg.dry_run)
            level = f"{plan.assessment.level} ({plan.assessment.score})" if plan else "-"
            log.info("%s#%s: %s; %s", job.repo, number, level, "; ".join(actions) or "nothing to do")

    def work(self) -> None:
        while True:
            job = self.jobs.get()
            try:
                self.process(job)
            except Exception:  # keep the worker alive; the next event retries
                log.exception("triage failed for %s", job)


def make_handler(bot: Bot):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # seconds per socket read; slow clients cannot hold a thread

        def _reply(self, status: int, text: str) -> None:
            data = (text + "\n").encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/healthz":
                self._reply(200, "ok")
            else:
                self._reply(404, "not found")

        def do_POST(self):
            if self.path != "/webhook":
                return self._reply(404, "not found")
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._reply(411, "length required")
            if length < 0 or length > MAX_BODY:
                return self._reply(413, "too large")
            body = self.rfile.read(length)
            self._reply(*bot.receive({k.lower(): v for k, v in self.headers.items()}, body))

        def log_message(self, fmt, *args):
            log.debug("http: " + fmt, *args)

    return Handler


def serve(cfg, auth) -> None:
    if not cfg.webhook_secret:
        raise SystemExit("WEBHOOK_SECRET is required to receive webhooks")
    bot = Bot(cfg, auth)
    threading.Thread(target=bot.work, daemon=True, name="triage-worker").start()
    server = ThreadingHTTPServer((cfg.host, cfg.port), make_handler(bot))
    log.info("listening on %s:%s (dry run: %s, auto-approve: %s)",
             cfg.host, cfg.port, cfg.dry_run, cfg.rules.auto_approve)
    server.serve_forever()
