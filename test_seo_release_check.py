import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from seo_release_check import Finding, Report, compare_builds, render


SCRIPT = Path(__file__).with_name("seo_release_check.py")
TITLE = "<title>Getting started</title>"
DESCRIPTION = '<meta name="description" content="How to get started.">'
CANONICAL = '<link rel="canonical" href="/docs/guide/">'
VALID_HEAD = TITLE + DESCRIPTION + CANONICAL


class ReleaseCheckTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.baseline = Path(temp.name) / "baseline"
        self.candidate = Path(temp.name) / "candidate"
        self.site_url = "https://example.test/docs/"

    def page(self, build, relative_path, head, body=""):
        file = build / relative_path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"<!doctype html><html><head>{head}</head><body>{body}</body></html>", encoding="utf-8")

    def guide_pair(self, before=VALID_HEAD, after=VALID_HEAD, body=""):
        self.page(self.baseline, "guide/index.html", before)
        self.page(self.candidate, "guide/index.html", after, body)

    def findings(self, excludes=()):
        return compare_builds(self.baseline, self.candidate, self.site_url, excludes).findings

    def run_cli(self, *arguments):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), str(self.baseline), str(self.candidate),
             "--site-url", self.site_url, *arguments],
            text=True, capture_output=True, check=False,
        )

    def test_resolves_relative_canonical_from_base_and_normalizes_default_port(self):
        before = TITLE + '<base href="../"><link rel="canonical" href="guide/">'
        after = TITLE + '<link rel="CANONICAL" href="https://EXAMPLE.test:443/docs/guide/#intro">'
        self.guide_pair(before, after)
        self.assertEqual(self.findings(), ())

    def test_treats_escaped_and_unicode_canonical_paths_as_equivalent(self):
        before = TITLE + '<link rel="canonical" href="/café/">'
        after = TITLE + '<link rel="canonical" href="/caf%C3%A9/">'
        self.guide_pair(before, after)
        self.assertEqual(self.findings(), ())

    def test_restrictive_googlebot_directive_takes_precedence_even_in_body(self):
        before = VALID_HEAD + '<meta name="robots" content="index, follow">'
        body = '<meta name="Googlebot" content="none">'
        self.guide_pair(before, before, body=body)
        self.assertEqual([(item.route, item.code) for item in self.findings()], [("/guide/", "NOINDEX_ADDED")])

    def test_ignores_metadata_inside_templates_and_unrelated_crawler_rules(self):
        head = VALID_HEAD + '<template><meta name="robots" content="noindex"><link rel="canonical" href="/other/"></template>'
        head += '<meta name="bingbot" content="noindex"><meta name="robots" content="max-snippet:0">'
        self.guide_pair(after=head, body='<link rel="canonical" href="/ignored/">')
        self.assertEqual(self.findings(), ())

    def test_uses_first_duplicate_html_attribute(self):
        self.guide_pair(after=VALID_HEAD + '<meta name="robots" content="noindex" content="index">')
        self.assertEqual([item.code for item in self.findings()], ["NOINDEX_ADDED"])

    def test_removed_indexable_page_and_ignored_drafts(self):
        noindex = TITLE + '<meta name="robots" content="noindex, follow">'
        self.guide_pair()
        self.page(self.baseline, "retired/index.html", TITLE)
        self.page(self.baseline, "drafts/preview.htm", noindex)
        self.page(self.baseline, "404.html", TITLE)
        self.page(self.candidate, "drafts/other.html", noindex)
        self.assertEqual([(item.route, item.code) for item in self.findings(("/404.html",))], [("/retired/", "PAGE_REMOVED")])

    def test_report_dropped_metadata_only_when_it_regresses(self):
        self.guide_pair(after="")
        self.page(self.baseline, "legacy.html", "")
        self.page(self.candidate, "legacy.html", "")
        self.page(self.candidate, "new.html", "")
        results = {(item.route, item.code, item.severity) for item in self.findings()}
        self.assertEqual(results, {
            ("/guide/", "TITLE_MISSING", "warning"),
            ("/guide/", "DESCRIPTION_REMOVED", "warning"),
            ("/guide/", "CANONICAL_REMOVED", "warning"),
            ("/new.html", "TITLE_MISSING", "warning"),
        })

    def test_canonical_points_off_site_conflicts_or_becomes_invalid(self):
        changes = {
            'https://staging.example.test/guide/': 'CANONICAL_ORIGIN_CHANGED',
            '/other/': 'CANONICAL_CHANGED',
            'https://example.test:99999/': 'CANONICAL_INVALID',
            'https:missing-host': 'CANONICAL_INVALID',
            '': 'CANONICAL_INVALID',
        }
        for destination, expected in changes.items():
            with self.subTest(destination=destination):
                self.guide_pair(after=f'{TITLE}{DESCRIPTION}<link rel="canonical" href="{destination}">')
                self.assertEqual([item.code for item in self.findings()], [expected])
        self.guide_pair(after=VALID_HEAD + '<link rel="canonical" href="/other/">')
        self.assertEqual([item.code for item in self.findings()], ['CANONICAL_CONFLICT'])
        self.guide_pair(after=VALID_HEAD + '<link rel="canonical" href="https://example.test/docs/guide/">')
        self.assertEqual(self.findings(), ())

    def test_exit_status_and_json_output(self):
        self.guide_pair(after=TITLE + CANONICAL)
        ordinary = self.run_cli("--format", "json")
        self.assertEqual(ordinary.returncode, 0, ordinary.stderr)
        report = json.loads(ordinary.stdout)
        self.assertEqual((report['baseline_pages'], report['candidate_pages']), (1, 1))
        self.assertEqual(report['findings'][0]['code'], 'DESCRIPTION_REMOVED')
        self.assertEqual(self.run_cli("--fail-on", "warning").returncode, 1)
        self.guide_pair(after=VALID_HEAD + '<meta name="robots" content="noindex">')
        self.assertEqual(self.run_cli().returncode, 1)
        self.assertEqual(self.run_cli("--fail-on", "never").returncode, 0)

    def test_input_errors_fail_instead_of_returning_an_empty_report(self):
        self.guide_pair()
        empty = self.run_cli("--exclude", "/*")
        self.assertEqual(empty.returncode, 2)
        self.assertIn("No HTML pages matched", empty.stderr)
        self.site_url = "example.test"
        bad_url = self.run_cli()
        self.assertEqual(bad_url.returncode, 2)
        self.assertIn("absolute HTTP(S)", bad_url.stderr)

    def test_markdown_report_escapes_html_and_table_delimiters(self):
        report = Report(1, 1, (Finding("/index/", "warning", "CANONICAL_CHANGED", "A | B <test>"),))
        self.assertIn("A &#124; B &lt;test&gt;", render(report, "markdown"))


if __name__ == "__main__":
    unittest.main()
