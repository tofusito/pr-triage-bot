import hashlib
import hmac
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from prtriage.config import Config
from prtriage.server import Bot, Job, RateLimiter, jobs_from_event, make_handler, verify_signature

SECRET = "test-secret"


def signed(payload: dict, event="pull_request", delivery="d1"):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {"x-hub-signature-256": sig, "x-github-event": event, "x-github-delivery": delivery}, body


def pr_event(action="opened", repo="acme/widgets", number=7):
    return {"action": action, "installation": {"id": 11}, "repository": {"full_name": repo},
            "pull_request": {"number": number}}


class FakeAuth:
    def token(self, installation):
        return "t"

    def login(self):
        return "triage-bot[bot]"


class SignatureTest(unittest.TestCase):
    def test_verify(self):
        headers, body = signed({"a": 1})
        self.assertTrue(verify_signature(SECRET, body, headers["x-hub-signature-256"]))
        self.assertFalse(verify_signature(SECRET, body + b" ", headers["x-hub-signature-256"]))
        self.assertFalse(verify_signature("", body, headers["x-hub-signature-256"]))
        self.assertFalse(verify_signature(SECRET, body, None))
        self.assertFalse(verify_signature(SECRET, body, "sha1=abc"))


class EventsTest(unittest.TestCase):
    def test_jobs(self):
        self.assertEqual(jobs_from_event("pull_request", pr_event()), [Job(11, "acme/widgets", number=7)])
        self.assertEqual(jobs_from_event("pull_request", pr_event("closed")), [])
        suite = {"action": "completed", "repository": {"full_name": "a/b"},
                 "check_suite": {"pull_requests": [{"number": 1}, {"number": 2}]}}
        self.assertEqual([j.number for j in jobs_from_event("check_suite", suite)], [1, 2])
        status = {"state": "success", "sha": "abc", "repository": {"full_name": "a/b"}}
        self.assertEqual(jobs_from_event("status", status), [Job(None, "a/b", sha="abc")])
        self.assertEqual(jobs_from_event("status", {**status, "state": "pending"}), [])
        self.assertEqual(jobs_from_event("issues", {"repository": {"full_name": "a/b"}}), [])


class RateLimiterTest(unittest.TestCase):
    def test_sliding_window(self):
        now = [0.0]
        limiter = RateLimiter(2, window=3600, clock=lambda: now[0])
        self.assertTrue(limiter.allow("a/b"))
        self.assertTrue(limiter.allow("a/b"))
        self.assertFalse(limiter.allow("a/b"))
        self.assertTrue(limiter.allow("c/d"))
        now[0] = 3600
        self.assertTrue(limiter.allow("a/b"))


class BotTest(unittest.TestCase):
    def make(self, **cfg):
        calls = []

        def fake_run(gh, repo, number, config, login, dry_run):
            calls.append((repo, number, dry_run))
            return None, []
        return Bot(Config(webhook_secret=SECRET, **cfg), FakeAuth(), run=fake_run), calls

    def test_rejects_bad_signature(self):
        bot, _ = self.make()
        headers, body = signed(pr_event())
        headers["x-hub-signature-256"] = "sha256=" + "0" * 64
        self.assertEqual(bot.receive(headers, body)[0], 401)

    def test_queue_dedupe_and_process(self):
        bot, calls = self.make()
        self.assertEqual(bot.receive(*signed(pr_event(), delivery="d1")), (202, "queued 1"))
        self.assertEqual(bot.receive(*signed(pr_event(), delivery="d1")), (200, "duplicate delivery"))
        self.assertEqual(bot.receive(*signed(pr_event("synchronize"), delivery="d2")), (202, "queued 0"))
        bot.process(bot.jobs.get_nowait())
        self.assertEqual(calls, [("acme/widgets", 7, True)])  # dry run is the default

    def test_failed_delivery_can_be_redelivered(self):
        bot, _ = self.make()
        bot.jobs.maxsize = 1
        bot.receive(*signed(pr_event(number=1), delivery="a"))
        self.assertEqual(bot.receive(*signed(pr_event(number=2), delivery="b")), (503, "queue full"))
        bot.jobs.get_nowait()
        self.assertEqual(bot.receive(*signed(pr_event(number=2), delivery="b")), (202, "queued 1"))

    def test_ping_and_bad_json(self):
        bot, _ = self.make()
        self.assertEqual(bot.receive(*signed({}, event="ping")), (200, "pong"))
        headers, _ = signed({}, delivery="d9")
        body = b"not json"
        headers["x-hub-signature-256"] = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
        self.assertEqual(bot.receive(headers, body)[0], 400)

    def test_allowed_repos(self):
        bot, _ = self.make(allowed_repos=("acme/widgets",))
        self.assertEqual(bot.receive(*signed(pr_event(repo="acme/other"), delivery="x")), (202, "queued 0"))
        self.assertEqual(bot.receive(*signed(pr_event(repo="Acme/Widgets"), delivery="y")), (202, "queued 1"))

    def test_rate_limit_skips_triage(self):
        bot, calls = self.make(max_triages_per_repo_per_hour=1)
        bot.process(Job(11, "acme/widgets", number=1))
        bot.process(Job(11, "acme/widgets", number=2))
        self.assertEqual([c[1] for c in calls], [1])


class ConfigTest(unittest.TestCase):
    def test_only_an_explicit_false_turns_dry_run_off(self):
        for value, expected in (("", True), ("true", True), ("ture", True), ("false", False), ("0", False)):
            self.assertEqual(Config.from_env({"DRY_RUN": value}).dry_run, expected, value)

    def test_auto_approve_typo_turns_it_off(self):
        self.assertFalse(Config.from_env({"AUTO_APPROVE": "yse"}).rules.auto_approve)


class HttpTest(unittest.TestCase):
    def test_end_to_end_over_http(self):
        bot, _ = BotTest.make(self)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(bot))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/healthz") as r:
                self.assertEqual(r.read(), b"ok\n")
            headers, body = signed(pr_event())
            with urllib.request.urlopen(urllib.request.Request(base + "/webhook", data=body, headers=headers)) as r:
                self.assertEqual(r.status, 202)
            bad = urllib.request.Request(base + "/webhook", data=body, headers={**headers, "x-hub-signature-256": "x"})
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(bad)
            self.assertEqual(err.exception.code, 401)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
