"""Official-versus-current injury display must not invent status conflicts."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required to exercise the renderer")
class OfficialDisplayTests(unittest.TestCase):
    def render(self, section, entries, meta=None):
        script = r"""
const fs=require('fs'),vm=require('vm');
const code=fs.readFileSync(process.argv[1],'utf8');
const helpers=code.slice(0,code.indexOf('function toast('));
const source=code.slice(code.indexOf('function source('),code.indexOf('function metric('));
const renderer=code.slice(code.indexOf('function renderOfficialInjuries('),code.indexOf('function renderInjuries('));
const input=JSON.parse(fs.readFileSync(0,'utf8'));
const context=vm.createContext({input});
process.stdout.write(vm.runInContext(helpers+source+renderer+'\nrenderOfficialInjuries(input.section,input.entries,input.meta);',context));
"""
        app = Path(__file__).resolve().parent.parent / "nfl_web" / "app.js"
        result = subprocess.run([shutil.which("node"), "-e", script, str(app)], text=True, check=True,
                                capture_output=True, input=json.dumps({"section": section, "entries": entries,
                                                                      "meta": meta or {"available": True, "stale": False}}))
        return result.stdout

    def section(self, espn_id="123"):
        return {"available": True, "complete": True, "entries": [{"full_name": "Example <CB>", "position": "CB", "espn_id": espn_id,
                                                                     "report_status": "Questionable", "report_primary_injury": "neck"}]}

    def test_difference_requires_exact_unique_identity_and_explicit_game_statuses(self):
        out = {"player": {"id": "123"}, "status": "Out", "date": "2026-11-28T21:38:00Z"}
        rendered = self.render(self.section(), [out])
        self.assertIn("Different current-feed status: Out", rendered)
        self.assertIn("not game-specific", rendered)
        self.assertIn("Example &lt;CB&gt;", rendered)
        for section, current in ((self.section(None), [out]), (self.section(), [{**out, "player": {"id": "999"}}]),
                                 (self.section(), [{**out, "status": "Active"}]), (self.section(), [{**out, "status": "Injured Reserve"}])):
            self.assertNotIn("Different current-feed status", self.render(section, current))
        self.assertIn("Multiple current-feed entries", self.render(self.section(), [out, out]))

    def test_partial_missing_and_empty_reports_do_not_confirm_availability(self):
        partial = self.render({**self.section(), "available": False, "complete": False}, [])
        self.assertIn("missing or incomplete", partial)
        self.assertIn("Questionable", partial)
        empty = self.render({"available": True, "complete": True, "entries": []}, [])
        self.assertIn("does not confirm everyone will play", empty)
        unavailable = self.render(None, [], {"available": False, "notice": "Past games are not reconstructed."})
        self.assertIn("Past games are not reconstructed", unavailable)
        stale = self.render(self.section(), [], {"available": True, "stale": True})
        self.assertIn("STALE / UNAVAILABLE", stale)
        self.assertIn("Cached official report is stale", stale)


if __name__ == "__main__":
    unittest.main()
