"""Exercise the actual availability renderer without a browser or network."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node is needed to execute the browser renderer")
class AvailabilityDisplayTests(unittest.TestCase):
    def render(self, data, meta=None):
        script = r"""
const fs = require('fs'), vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
const helpers = code.slice(0, code.indexOf('function toast('));
const source = code.slice(code.indexOf('function source('), code.indexOf('function metric('));
const renderer = code.slice(code.indexOf('function renderCurrentAvailability('), code.indexOf('function chart('));
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const context = vm.createContext({input});
process.stdout.write(vm.runInContext(helpers + source + renderer + '\nrenderCurrentAvailability(input);', context));
"""
        result = subprocess.run(
            [NODE, "-e", script, str(ROOT / "nfl_web" / "app.js")],
            input=json.dumps({"data": data, "meta": meta or {"stale": False}}),
            text=True, capture_output=True, check=True,
        )
        return result.stdout

    def test_conflicting_reports_are_visible_even_when_fetch_is_fresh(self):
        rendered = self.render({"match_count": 2, "report": None, "status": None})
        self.assertIn("warning", rendered)
        self.assertRegex(rendered.lower(), r"ambiguous|conflicting|multiple")

    def test_stale_active_report_does_not_hide_failed_refresh(self):
        rendered = self.render(
            {"match_count": 1, "report": {"status": "Active"}, "status": "Active"},
            {"stale": True, "error": "Source unavailable"},
        )
        self.assertIn("warning", rendered)
        self.assertRegex(rendered.lower(), r"stale|could not be refreshed|refresh failed|unavailable")

    def test_report_without_status_remains_visible(self):
        rendered = self.render({"match_count": 1, "status": None,
                                "report": {"description": "Missed practice with an ankle injury."}})
        self.assertIn("Missed practice", rendered)
        self.assertRegex(rendered.lower(), r"unknown|not reported|unconfirmed")

    def test_out_warning_is_current_conditional_and_escaped(self):
        rendered = self.render({
            "match_count": 1, "status": "Out", "game_specific_confirmation": False,
            "notice": "Current reporting, not a reconstructed historical status or confirmation for the selected game.",
            "report": {"status": "Out", "description": "<img src=x onerror=alert(1)> ankle",
                       "date": "2026-11-28T16:58:00Z", "url": "javascript:alert(1)"},
        }, {"stale": False, "source": "ESPN", "fetched_at": "2026-11-28T17:13:00Z"})
        self.assertIn("Current report: Out", rendered)
        self.assertIn("conditional on playing", rendered)
        self.assertIn("selected game", rendered)
        self.assertIn("&lt;img", rendered)
        self.assertNotIn("<img", rendered)
        self.assertNotIn('href="javascript:', rendered)
        self.assertIn("retrieved", rendered)
        self.assertRegex(rendered.lower(), r"historical|past kickoff")


if __name__ == "__main__":
    unittest.main()
