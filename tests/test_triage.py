import unittest
from unittest import mock

from prtriage import triage
from prtriage.config import Config
from tests.fakes import GREEN, REPO, FakeGitHub, file, pull

BOT = "triage-bot[bot]"
OWNERS = "* @acme/core\nsrc/auth/ @alice @bob\n"


def run(gh, dry_run=False, **cfg):
    return triage.run(gh, REPO, 7, Config(**cfg), BOT, dry_run=dry_run)


class CiStateTest(unittest.TestCase):
    def state(self, runs=(), statuses=()):
        return triage.ci_state(FakeGitHub(pull(), [], check_runs=runs, statuses=statuses), REPO, "abc")

    def test_states(self):
        self.assertEqual(self.state(), "none")
        self.assertEqual(self.state(GREEN), "success")
        self.assertEqual(self.state(GREEN + [{"status": "in_progress", "conclusion": None}]), "pending")
        self.assertEqual(self.state(GREEN + [{"status": "completed", "conclusion": "timed_out"}]), "failure")
        self.assertEqual(self.state([{"status": "completed", "conclusion": "skipped"}]), "success")
        self.assertEqual(self.state(GREEN, [{"state": "error"}]), "failure")
        self.assertEqual(self.state(GREEN, [{"state": "pending"}]), "pending")


class TriageFlowTest(unittest.TestCase):
    def test_dry_run_reads_but_never_writes(self):
        gh = FakeGitHub(pull(), [file("src/auth/limit.py", 40)], OWNERS, check_runs=GREEN)
        plan, actions = run(gh, dry_run=True)
        self.assertEqual(gh.writes, [])
        self.assertTrue(all(a.startswith("[dry run]") for a in actions))
        self.assertEqual(plan.assessment.level, "medium")

    def test_comment_reviewers_and_no_approval_for_risky_pr(self):
        gh = FakeGitHub(pull(), [file("src/auth/limit.py", 40)], OWNERS, check_runs=GREEN)
        plan, _ = run(gh)
        self.assertEqual(plan.users, ("bob",))  # the author (alice) is skipped
        posted = [w for w in gh.writes if w[1].endswith("/issues/7/comments")]
        self.assertEqual(len(posted), 1)
        self.assertIn("### PR triage: medium risk (40/100)", posted[0][2]["body"])
        self.assertIn(("POST", f"/repos/{REPO}/pulls/7/requested_reviewers",
                       {"reviewers": ["bob"], "team_reviewers": []}), gh.writes)
        self.assertFalse(any(w[1].endswith("/reviews") for w in gh.writes))

    def test_people_who_already_reviewed_are_not_asked_again(self):
        reviews = [{"id": 1, "user": {"login": "bob"}, "state": "COMMENTED", "commit_id": "old"}]
        gh = FakeGitHub(pull(), [file("src/auth/limit.py", 40)], OWNERS, check_runs=GREEN, reviews=reviews)
        plan, _ = run(gh)
        self.assertEqual(plan.users, ())

    def test_earlier_approval_is_withdrawn_when_pr_stops_being_trivial(self):
        reviews = [{"id": 31, "user": {"login": BOT}, "state": "APPROVED", "commit_id": "0ld0ld0"}]
        gh = FakeGitHub(pull(), [file("README.md"), file("src/a.py")], check_runs=GREEN, reviews=reviews)
        _, actions = run(gh)
        dismiss = next(w for w in gh.writes if w[0] == "PUT")
        self.assertEqual(dismiss[1], f"/repos/{REPO}/pulls/7/reviews/31/dismissals")
        self.assertEqual(dismiss[2]["event"], "DISMISS")
        self.assertIn("withdraw the earlier approval of commit 0ld0ld0", actions)

    def test_teams_from_same_org_are_requested(self):
        gh = FakeGitHub(pull(), [file("README.md")], "* @acme/core @other-org/team\n", check_runs=GREEN)
        plan, _ = run(gh)
        self.assertEqual((plan.users, plan.teams), ((), ("core",)))
        self.assertIn("`@acme/core`", plan.comment)

    def test_docs_pr_with_green_ci_is_approved_on_the_checked_commit(self):
        gh = FakeGitHub(pull(), [file("README.md", 3, 1)], check_runs=GREEN)
        _, actions = run(gh)
        review = next(w for w in gh.writes if w[1].endswith("/pulls/7/reviews"))
        self.assertEqual(review[2]["event"], "APPROVE")
        self.assertEqual(review[2]["commit_id"], "abc1234def")
        self.assertIn("approve the PR", actions)

    def test_no_approval_if_head_moved(self):
        gh = FakeGitHub(pull(), [file("README.md")], check_runs=GREEN)
        original_get = gh.get
        calls = {"n": 0}

        def moving_get(path):
            data = original_get(path)
            if path == f"/repos/{REPO}/pulls/7":
                calls["n"] += 1
                if calls["n"] > 1:  # the second read happens right before approving
                    return {**data, "head": {"sha": "fffffff"}}
            return data
        gh.get = moving_get
        _, actions = run(gh)
        self.assertFalse(any(w[1].endswith("/reviews") for w in gh.writes))
        self.assertTrue(any(a.startswith("skipped: approve the PR") for a in actions))

    def test_already_approved_commit_is_not_approved_again(self):
        reviews = [{"user": {"login": BOT}, "state": "APPROVED", "commit_id": "abc1234def"}]
        gh = FakeGitHub(pull(), [file("README.md")], check_runs=GREEN, reviews=reviews)
        _, actions = run(gh)
        self.assertIn("already approved this commit", actions)
        self.assertFalse(any(w[1].endswith("/reviews") for w in gh.writes))

    def test_existing_comment_is_updated_and_identical_comment_left_alone(self):
        gh = FakeGitHub(pull(), [file("src/a.py", 10), file("tests/test_a.py", 5)], check_runs=GREEN)
        plan, _ = run(gh, dry_run=True)
        gh.comments = [{"id": 99, "user": {"login": BOT}, "body": plan.comment}]
        run(gh)
        self.assertEqual(gh.writes, [])
        gh.comments = [{"id": 99, "user": {"login": BOT}, "body": "<!-- pr-triage-bot level=high -->\nold"}]
        run(gh)
        self.assertEqual(gh.writes[0][:2], ("PATCH", f"/repos/{REPO}/issues/comments/99"))

    def test_a_marker_comment_from_someone_else_is_ignored(self):
        gh = FakeGitHub(pull(), [file("README.md")], comments=[
            {"id": 5, "user": {"login": "mallory"}, "body": "<!-- pr-triage-bot level=low -->"}])
        run(gh)
        self.assertEqual(gh.writes[0][:2], ("POST", f"/repos/{REPO}/issues/7/comments"))

    def test_slack_only_when_level_reaches_threshold_and_changes(self):
        hook = "https://hooks.slack.example/T/B/X"
        with mock.patch.object(triage, "post_slack") as slack:
            run(FakeGitHub(pull(), [file("README.md")], check_runs=GREEN), slack_webhook_url=hook)
            slack.assert_not_called()  # low risk
            risky = [file("src/auth/x.py", 600)]
            run(FakeGitHub(pull(), risky, check_runs=GREEN), slack_webhook_url=hook)
            self.assertEqual(slack.call_count, 1)
            old = [{"id": 1, "user": {"login": BOT}, "body": "<!-- pr-triage-bot level=high -->"}]
            run(FakeGitHub(pull(), risky, check_runs=GREEN, comments=old), slack_webhook_url=hook)
            self.assertEqual(slack.call_count, 1)  # already reported at this level

    def test_closed_pr_is_skipped(self):
        gh = FakeGitHub(pull(state="closed"), [file("README.md")])
        plan, actions = run(gh)
        self.assertIsNone(plan)
        self.assertEqual(gh.writes, [])

    def test_slack_text_is_escaped(self):
        self.assertEqual(triage.slack_escape("<!channel> & co"), "&lt;!channel&gt; &amp; co")


if __name__ == "__main__":
    unittest.main()
