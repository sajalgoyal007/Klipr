"""Compile all engine modules and both resolved template scripts, plus n8n JS."""
import json
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ENGINE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ENGINE))
from web_renderer import _template_html

for path in ENGINE.glob("*.py"):
    py_compile.compile(str(path),doraise=True)
    print("PY_COMPILE_OK",path.name)
node=shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
with tempfile.TemporaryDirectory() as tmp:
    for mode in ("animated_2d","motion_graphics"):
        js="\n;\n".join(re.findall(r"<script[^>]*>(.*?)</script>",_template_html(mode),re.S))
        path=Path(tmp)/(mode+".js");path.write_text(js,encoding="utf-8")
        subprocess.run([node,"--check",str(path)],check=True)
        print("NODE_CHECK_OK",mode)
    workflow=json.loads((ENGINE.parent/"n8n/klipr_autopilot_workflow.json").read_text(encoding="utf-8"))
    nodes=workflow["nodes"]
    assert nodes[0]["parameters"]["rule"]["interval"][0]["hoursInterval"]==4
    assert [n["parameters"]["url"] for n in nodes if "url" in n["parameters"]]==["={{ $env.KLIPR_ENGINE_URL || 'http://127.0.0.1:8001' }}/scout","={{ $env.KLIPR_ENGINE_URL || 'http://127.0.0.1:8001' }}/produce"]
    js="function notify(items) {"+nodes[-1]["parameters"]["jsCode"]+"}\n"
    js+="for (const status of ['ok','idle','skipped']) { const result=notify([{json:{status,draft_id:status==='ok'?1:null,draft_status:'waiting_ok',title:'नई कहानी'}}]); if (!result[0].json.notification) throw Error('missing notification'); }"
    path=Path(tmp)/"workflow.js";path.write_text(js,encoding="utf-8")
    subprocess.run([node,str(path)],check=True)
    print("N8N_SCHEMA_AND_NOTIFICATION_OK")
print("VERDICT: PASS")
