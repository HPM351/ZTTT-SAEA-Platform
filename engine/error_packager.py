# -*- coding: utf-8 -*-
"""
报错打包器（内嵌版）— HPM_opt_Web 优化引擎报错自动收集
========================================================
用法: 在 except 块里调用 ErrorPackager(...).capture() 即可。
自动收集: traceback / 参数快照 / 项目文件清单 / 项目内最近日志(CST solver),
打包成 zip 到 error_packages/(可用环境变量 ERRPACK_OUT_DIR 覆盖)。
仅标准库,Python 3.6+。
"""

import datetime
import json
import os
import sys
import traceback
import zipfile


def _ts():
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def _tail(path, n=200):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return "".join(lines[-n:])
    except OSError:
        return ""


def _recent_logs(project, minutes=60, exts=(".log", ".txt", ".msg")):
    out = {}
    if not project or not os.path.isdir(project):
        return out
    cutoff = datetime.datetime.now().timestamp() - minutes * 60
    try:
        for fn in sorted(os.listdir(project)):
            p = os.path.join(project, fn)
            try:
                if os.path.isfile(p) and os.path.getmtime(p) >= cutoff and fn.lower().endswith(exts):
                    out[p] = _tail(p)
            except OSError:
                continue
    except OSError:
        pass
    return out


class ErrorPackager:
    def __init__(self, name="job", out=None, cfg=None, project=None,
                 tail=200, transport=None, extra=None):
        self.name = name
        if out is None:
            from project_config import get_error_packages_dir
            self.out = str(get_error_packages_dir())
        else:
            self.out = str(out)
        self.cfg = cfg
        self.project = project
        self.tail = tail
        self.transport = transport
        self.extra = extra

    def _pkg_dir(self):
        return os.path.join(self.out, f"{_ts()}_{self.name}")

    def _write(self, pkg, fn, text):
        with open(os.path.join(pkg, fn), "w", encoding="utf-8") as f:
            f.write(text)

    def capture(self, exc_info=None):
        pkg = self._pkg_dir()
        os.makedirs(self.out, exist_ok=True)
        os.makedirs(pkg, exist_ok=True)

        if exc_info is None:
            exc_info = sys.exc_info()
        if exc_info[0] is None:
            err_text = "(capture() called outside an exception handler)"
        else:
            err_text = "".join(traceback.format_exception(*exc_info))
        self._write(pkg, "error.txt", err_text)

        cmd_lines = ["argv=" + " ".join(sys.argv), "cwd=" + os.getcwd(),
                     f"name={self.name}", f"time={_ts()}"]
        for k in ("CST_", "PYTHONPATH", "PATH"):
            v = os.environ.get(k)
            if v:
                cmd_lines.append(f"{k}={v[:500]}")
        self._write(pkg, "command.txt", "\n".join(cmd_lines) + "\n")

        if self.cfg is not None:
            try:
                self._write(pkg, "params.json",
                            json.dumps(self.cfg, indent=2, ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                self._write(pkg, "params.json", repr(self.cfg))

        if self.extra:
            self._write(pkg, "extra.json",
                        json.dumps(self.extra, indent=2, ensure_ascii=False, default=str))

        if self.project and os.path.isdir(self.project):
            lines = []
            try:
                for fn in sorted(os.listdir(self.project)):
                    p = os.path.join(self.project, fn)
                    try:
                        if os.path.isfile(p):
                            lines.append(f"{os.path.getsize(p):>10}  {p}")
                    except OSError:
                        continue
            except OSError:
                pass
            self._write(pkg, "project_tree.txt", "\n".join(lines[-self.tail:]) + "\n")
            for log_path, content in _recent_logs(self.project).items():
                safe = os.path.basename(log_path).replace(" ", "_")
                self._write(pkg, "log_" + safe, content)

        zpath = os.path.join(pkg, f"{self.name}.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for fn in os.listdir(pkg):
                if fn.endswith(".zip"):
                    continue
                z.write(os.path.join(pkg, fn), fn)

        print(f"[error-packager] 报错包已生成: {zpath}", flush=True)
        if self.transport:
            try:
                self.transport(zpath)
            except Exception as e:  # noqa: BLE001
                print(f"[error-packager] 传输失败: {e}", flush=True)
        return zpath


def error_pack(**kwargs):
    def deco(fn):
        def wrapper(*a, **kw):
            with ErrorPackager(**kwargs):
                return fn(*a, **kw)
        return wrapper
    return deco
