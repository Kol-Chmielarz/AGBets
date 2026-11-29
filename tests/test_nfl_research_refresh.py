"""A failed current-player recheck must not leave a prior projection visible."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node is required for the browser-flow check")
class ResearchRefreshTests(unittest.TestCase):
    def test_failed_recheck_clears_old_candidate_and_saved_observation(self):
        script = r"""
const fs=require('fs'), vm=require('vm');
const code=fs.readFileSync(process.argv[1],'utf8');
const elements={};
const document={getElementById:id=>elements[id]??=( {value:'20.5',innerHTML:'OLD PROJECTION',hidden:false,disabled:false,reportValidity:()=>true} )};
const context=vm.createContext({document,URLSearchParams});
vm.runInContext(code.slice(0,code.indexOf('const guarded =')),context);
(async()=>{
const result=await vm.runInContext(`(async()=>{
 state.selected={id:'123',date:'2026-11-29T18:00:00Z'};
 state.analysis={old:true};
 currentPlayer=()=>({id:'4241479',name:'Tua Tagovailoa',position:'QB'});
 ownTeam=()=>({id:'1',abbreviation:'ATL'});
 api=async()=>{throw Error('Current source failed');};
 for(const id of ['candidate-forecast','usage','tracking','opportunities'])$(id).innerHTML='OLD PROJECTION';
 await analyze();
 return {candidate:$('candidate-forecast').innerHTML,usage:$('usage').innerHTML,tracking:$('tracking').innerHTML,opportunities:$('opportunities').innerHTML,analysis:$('analysis').innerHTML,savedHidden:$('save-panel').hidden,current:state.analysis};
})()`,context);
process.stdout.write(JSON.stringify(result));
})().catch(e=>{process.stderr.write(String(e));process.exitCode=1;});
"""
        app = Path(__file__).resolve().parent.parent / "nfl_web" / "app.js"
        run = subprocess.run([shutil.which("node"), "-e", script, str(app)], check=True, text=True, capture_output=True)
        result = json.loads(run.stdout)
        for field in ("candidate", "usage", "tracking", "opportunities"):
            self.assertEqual(result[field], "")
        self.assertIn("Current source failed", result["analysis"])
        self.assertTrue(result["savedHidden"])
        self.assertIsNone(result["current"])


if __name__ == "__main__":
    unittest.main()
