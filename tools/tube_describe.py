"""兼容入口：几何级管型描述已移进 engine/tube_describe.py（三件套的知识件要用），这里只做转发。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.tube_describe import *  # noqa: E402,F401,F403
from engine import tube_describe as _td  # noqa: E402

describe = _td.describe
read_project = _td.read_project
build_model = _td.build_model
parameter_values = _td.parameter_values
roles_text = _td.roles_text
tube_section = _td.tube_section
v_bh = _td.v_bh

if __name__ == "__main__":
    _td.main()
