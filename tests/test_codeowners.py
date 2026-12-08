import unittest

from prtriage.codeowners import compile_pattern, owners_for, parse

SAMPLE = """
# Default owners
*       @acme/core
*.js    @js-owner  # inline comment
/build/logs/ @doctocat
docs/*  docs@example.com
apps/   @octocat
/scripts/ @doctocat @octocat
/apps/github
"""


class PatternTest(unittest.TestCase):
    def assertMatches(self, pattern, yes=(), no=()):
        regex = compile_pattern(pattern)
        for path in yes:
            self.assertTrue(regex.match(path), f"{pattern!r} should match {path!r}")
        for path in no:
            self.assertFalse(regex.match(path), f"{pattern!r} should not match {path!r}")

    def test_github_documented_examples(self):
        self.assertMatches("*.js", yes=["a.js", "src/deep/b.js"], no=["a.jsx"])
        self.assertMatches("/build/logs/", yes=["build/logs/x.log", "build/logs/a/b"], no=["src/build/logs/x"])
        self.assertMatches("docs/*", yes=["docs/start.md"], no=["docs/build-app/troubleshooting.md"])
        self.assertMatches("apps/", yes=["apps/x", "src/apps/y/z"], no=["myapps/x"])
        self.assertMatches("**/logs", yes=["logs/a", "build/logs/a", "deeply/nested/logs"], no=["logsx/a"])
        self.assertMatches("/docs/**", yes=["docs/a/b.md"], no=["src/docs/a.md"])
        self.assertMatches("Dockerfile", yes=["Dockerfile", "svc/Dockerfile"], no=["Dockerfile.dev"])
        self.assertMatches("**/foo*", yes=["foo1/x.py", "a/foobar"], no=["a/bfoo"])


class OwnersTest(unittest.TestCase):
    def test_last_match_wins_and_empty_rule_clears(self):
        rules = parse(SAMPLE)
        self.assertEqual(owners_for(rules, ["README.md"]), ["@acme/core"])
        self.assertEqual(owners_for(rules, ["src/app.js"]), ["@js-owner"])
        self.assertEqual(owners_for(rules, ["scripts/run.sh"]), ["@doctocat", "@octocat"])
        self.assertEqual(owners_for(rules, ["docs/guide.md"]), ["docs@example.com"])
        self.assertEqual(owners_for(rules, ["apps/github/x.py"]), [])

    def test_collects_unique_owners_across_files(self):
        rules = parse(SAMPLE)
        self.assertEqual(owners_for(rules, ["a.js", "b.js", "README.md"]), ["@js-owner", "@acme/core"])

    def test_empty_file(self):
        self.assertEqual(owners_for(parse(""), ["a.py"]), [])


if __name__ == "__main__":
    unittest.main()
