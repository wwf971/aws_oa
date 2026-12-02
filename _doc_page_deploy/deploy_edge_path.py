# the edge of the deployment service as its scripts need it: backend/deploy_edge.py
# (what an entry is, where a release lies, the prefix of the way in), importable
# from a script of this folder without putting the whole backend on its path.

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("deploy_edge", str(Path(__file__).resolve().parent / "backend" / "deploy_edge.py"))
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

PREFIX_GATE = _module.PREFIX_GATE
PREFIX_SYSTEM = _module.PREFIX_SYSTEM
