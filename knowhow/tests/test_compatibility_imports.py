"""ltspice_knowhow stays self-contained: it imports no Radia package and
nothing of the ltspice_mcp server, so it loads without the server."""
import os
from pathlib import Path
import subprocess
import sys


def test_knowhow_import_is_self_contained():
    source = Path(__file__).resolve().parents[2] / "src"
    code = (
        "import sys; from ltspice_knowhow import topology_signature; "
        "assert topology_signature('R1 a 0 1k\\n.end\\n'); "
        "bad = [m for m in sys.modules if m.split('.')[0] in "
        "{'radia', 'radia_simulink', 'radia_mcp', 'ltspice_mcp'}]; "
        "assert not bad, bad"
    )
    env = dict(os.environ, PYTHONPATH=str(source))
    subprocess.run([sys.executable, "-c", code], env=env, check=True, capture_output=True, text=True)
