import unittest
from dataclasses import replace

from prtriage.rules import Commit, FileChange, PullFacts, Rules, assess, bump_kind, code_span

DEPENDABOT = "dependabot[bot]"


BOT_COMMIT = Commit(DEPENDABOT, "web-flow", True)


def facts(*files, title="Change things", author="alice", ci="success", **kw):
    if author == DEPENDABOT:
        kw.setdefault("commits", (BOT_COMMIT,))
    return PullFacts(title=title, author=author, files=tuple(files), ci=ci, **kw)


class ScoreTest(unittest.TestCase):
    def test_small_tested_change_is_low(self):
        a = assess(facts(FileChange("src/app.py", 10, 2), FileChange("tests/test_app.py", 8, 0)))
        self.assertEqual((a.score, a.level), (0, "low"))

    def test_untested_sensitive_change_with_red_ci_is_high(self):
        a = assess(facts(FileChange("src/auth/login.py", 300, 50), ci="failure"))
        self.assertEqual((a.score, a.level), (20 + 25 + 15 + 25, "high"))
        self.assertIn("`src/auth/login.py`", a.signals[1].detail)

    def test_rename_out_of_a_sensitive_folder_counts(self):
        a = assess(facts(FileChange("src/util.py", 0, 0, old_path="src/security/util.py")))
        self.assertEqual(a.signals[1].points, 25)

    def test_lock_files_do_not_inflate_size(self):
        a = assess(facts(FileChange("package.json", 1, 1), FileChange("package-lock.json", 4000, 3000)))
        self.assertEqual(a.signals[0].points, 0)
        self.assertIn("lock files not counted", a.signals[0].detail)

    def test_many_files(self):
        a = assess(facts(*[FileChange(f"tests/t{i}.py", 1, 0) for i in range(31)]))
        self.assertEqual(a.signals[0].points, 10)

    def test_pending_ci_is_medium_risk_on_its_own_terms(self):
        a = assess(facts(FileChange("src/app.py", 300, 0), ci="pending"))
        self.assertEqual((a.score, a.level), (20 + 15 + 10, "medium"))

    def test_file_names_cannot_mention_people(self):
        a = assess(facts(FileChange("auth/@everyone`x.py", 1, 0)))
        self.assertEqual(a.signals[1].detail, "`auth/@everyone'x.py`")

    def test_file_names_cannot_split_table_cells_or_lines(self):
        self.assertEqual(code_span("auth/a|@victim|b\nx"), "`auth/a\\|@victim\\|b?x`")

    def test_sensitive_match_ignores_case(self):
        self.assertEqual(assess(facts(FileChange("src/Auth/login.py", 1, 0))).signals[1].points, 25)


class ApproveTest(unittest.TestCase):
    def test_docs_only_with_green_ci(self):
        a = assess(facts(FileChange("README.md", 5, 1), FileChange("docs/guide.md", 20, 0)))
        self.assertTrue(a.approve)
        self.assertEqual(a.kind, "docs")

    def test_docs_wait_for_ci(self):
        for ci in ("pending", "none", "failure"):
            a = assess(facts(FileChange("README.md", 5, 1), ci=ci))
            self.assertFalse(a.approve, ci)
            self.assertIn(f"CI is {ci}", a.reason)

    def test_draft_is_never_approved(self):
        self.assertFalse(assess(facts(FileChange("README.md", 1, 0), draft=True)).approve)

    def test_code_in_a_docs_folder_is_not_docs(self):
        for path in ("src/app/docs/__init__.py", "docs/conf.py", "Docs/run.sh"):
            self.assertFalse(assess(facts(FileChange(path, 1, 0))).approve, path)

    def test_docs_plus_code_is_not_trivial(self):
        self.assertFalse(assess(facts(FileChange("README.md", 1, 0), FileChange("src/a.py", 1, 0))).approve)

    def test_agent_instruction_files_are_not_docs(self):
        for path in ("AGENTS.md", "pkg/sub/AGENTS.md", "CLAUDE.md", "docs/claude.md", "GEMINI.md",
                     ".github/copilot-instructions.md", ".github/instructions/py.instructions.md",
                     ".github/ISSUE_TEMPLATE/bug.md", ".cursor/rules/style.md", ".claude/commands/x.md",
                     "SECURITY.md", "AGENT.md", "CONVENTIONS.md", ".windsurf/rules/a.md", ".clinerules",
                     ".clinerules/style.md", ".roo/rules.md", ".kiro/steering/x.md", ".junie/guidelines.md",
                     ".gemini/styleguide.md"):
            a = assess(facts(FileChange(path, 1, 0)))
            self.assertFalse(a.approve, path)
            self.assertEqual(a.reason, "touches sensitive files", path)

    def test_markdown_in_any_hidden_folder_is_not_docs(self):
        for path in (".vscode/notes.md", "pkg/.newtool/rules.md", ".hidden.md"):
            a = assess(facts(FileChange(path, 1, 0)))
            self.assertFalse(a.approve, path)
            self.assertIsNone(a.kind, path)

    def test_plain_markdown_stays_docs(self):
        for path in ("README.md", "docs/agents-overview.md", "src/github/README.md"):
            self.assertTrue(assess(facts(FileChange(path, 1, 0))).approve, path)

    def test_uppercase_sensitive_names_match_any_case(self):
        for path in ("dockerfile", "docs/codeowners", "Claude.md"):
            self.assertEqual(assess(facts(FileChange(path, 1, 0))).reason, "touches sensitive files", path)

    def test_sensitive_docs_path_is_not_trivial(self):
        a = assess(facts(FileChange("docs/CODEOWNERS", 1, 0)))
        self.assertFalse(a.approve)
        self.assertEqual(a.reason, "touches sensitive files")

    def test_dependabot_patch_and_minor_bumps(self):
        for title in ("Bump lodash from 4.17.20 to 4.17.21", "build(deps): bump requests from 2.31.0 to 2.32.3 in /api"):
            a = assess(facts(FileChange("package.json", 1, 1), FileChange("package-lock.json", 30, 30),
                             title=title, author=DEPENDABOT))
            self.assertTrue(a.approve, title)
            self.assertEqual(a.kind, "dependency")

    def test_major_bumps_are_not_trivial(self):
        for title in ("Bump lodash from 4.17.21 to 5.0.0", "Bump tiny from 0.3.1 to 0.4.0", "Bump x from 2.0.0 to 1.9.0"):
            a = assess(facts(FileChange("package.json", 1, 1), title=title, author=DEPENDABOT))
            self.assertFalse(a.approve, title)

    def test_human_commit_on_a_bot_branch_is_not_trusted(self):
        pushed = (BOT_COMMIT, Commit("mallory", "mallory", True))
        faked = (Commit(DEPENDABOT, DEPENDABOT, False),)  # author can be faked, GitHub's signature cannot
        for commits in (pushed, faked, ()):
            a = assess(facts(FileChange("package.json", 1, 1), title="Bump lodash from 4.17.20 to 4.17.21",
                             author=DEPENDABOT, commits=commits))
            self.assertFalse(a.approve, commits)
            self.assertIn("TRUSTED_BUMP_AUTHORS", a.reason)

    def test_bump_title_from_a_human_is_not_trusted(self):
        a = assess(facts(FileChange("package.json", 1, 1), title="Bump lodash from 4.17.20 to 4.17.21"))
        self.assertFalse(a.approve)
        self.assertIn("TRUSTED_BUMP_AUTHORS", a.reason)

    def test_bump_that_touches_code_is_not_trivial(self):
        a = assess(facts(FileChange("package.json", 1, 1), FileChange("src/index.js", 1, 1),
                         title="Bump lodash from 4.17.20 to 4.17.21", author=DEPENDABOT))
        self.assertFalse(a.approve)

    def test_workflow_bumps_are_sensitive(self):
        a = assess(facts(FileChange(".github/workflows/ci.yml", 1, 1),
                         title="Bump actions/checkout from 4.1.0 to 4.1.1", author=DEPENDABOT))
        self.assertFalse(a.approve)

    def test_auto_approve_off(self):
        a = assess(facts(FileChange("README.md", 1, 0)), replace(Rules(), auto_approve=False))
        self.assertEqual((a.approve, a.reason), (False, "auto-approve is turned off"))

    def test_truncated_file_list_is_never_trivial(self):
        self.assertFalse(assess(facts(FileChange("README.md", 1, 0), files_truncated=True)).approve)

    def test_bump_kind(self):
        self.assertEqual(bump_kind("1.2.3", "1.2.4"), "patch")
        self.assertEqual(bump_kind("1.2.3", "1.3.0"), "minor")
        self.assertEqual(bump_kind("1.2.3", "2.0.0"), "major")
        self.assertEqual(bump_kind("0.3.1", "0.3.2"), "patch")
        self.assertEqual(bump_kind("1.2.3", "1.2.3"), "downgrade")
        self.assertEqual(bump_kind("0.0.1", "0.0.2"), "major")
        self.assertEqual(bump_kind("1.2.3", "1.2.4-rc.1"), "pre-release or unusual")


if __name__ == "__main__":
    unittest.main()
