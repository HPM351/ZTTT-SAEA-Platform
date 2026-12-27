"""Local, bounded MAGIC3D discovery. Never execute a candidate or load its DLLs."""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from project_config import get_magic_config, _is_valid_pe_file
from .magic_paths import local
from .magic_source import require

MAGIC_BIN = re.compile(r"magic3d(?:[_-](dbl|double|sng|single))?\.exe", re.I)
PRECISION = {"dbl": "双精度", "double": "双精度", "sng": "单精度", "single": "单精度"}


def describe(path):
    exe = local(str(path).strip().strip('"'))
    match = MAGIC_BIN.fullmatch(exe.name)
    require(match, "请选择 MAGIC3D 求解器，不能使用 MAGIC2D、查看器或其他程序")
    require(_is_valid_pe_file(exe), "缺少有效的 Windows 可执行文件头，未识别为 MAGIC3D")
    precision = PRECISION.get((match[1] or "").lower(), "精度未标注")
    return dict(path=str(exe), directory=str(exe.parent), precision=precision, size=exe.stat().st_size,
                available=True, detail="已检查本机路径、文件名和可执行文件头，未启动求解器或检查许可证")


def _drives():
    if os.name != "nt":
        return []
    import ctypes
    kernel = ctypes.windll.kernel32
    mask = kernel.GetLogicalDrives()
    return [Path(f"{chr(65+n)}:\\") for n in range(26)
            if mask & (1 << n) and kernel.GetDriveTypeW(f"{chr(65+n)}:\\") == 3]


def _registry():
    if os.name != "nt":
        return
    import winreg
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                with winreg.OpenKey(hive, key) as parent:
                    for i in range(winreg.QueryInfoKey(parent)[0]):
                        try:
                            with winreg.OpenKey(parent, winreg.EnumKey(parent, i)) as item:
                                title = str(winreg.QueryValueEx(item, "DisplayName")[0])
                                if "magic" in title.lower():
                                    yield Path(str(winreg.QueryValueEx(item, "InstallLocation")[0]).strip('"'))
                        except OSError:
                            continue
            except OSError:
                continue


def _candidates(folder):
    try:
        directory = local(folder, file=False)
        if not directory.is_dir():
            return
        for item in directory.iterdir():
            if MAGIC_BIN.fullmatch(item.name):
                yield item
    except (ValueError, OSError):
        return


def _locations():
    configured = get_magic_config()["exe"]
    if configured:
        yield Path(configured).parent
    for var in ("MAGIC_HOME", "MAGIC_DIR"):
        if os.environ.get(var):
            yield Path(os.environ[var])
    yield from _registry()
    bases = set()
    for disk in _drives():
        bases.update([disk, disk/"Program Files", disk/"Program Files (x86)", disk/"Apps", disk/"Software"])
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(key):
            bases.add(Path(os.environ[key]))
    for folder in bases:
        try:
            for d in local(folder, file=False).iterdir():
                if "magic" in d.name.lower():
                    yield d
        except (OSError, ValueError):
            continue


def scan(folders=None):
    choices = {}
    for d in set(_locations() if folders is None else folders):
        for folder in (d, d/"bin", d/"bin64", d/"x64"):
            for exe in _candidates(folder):
                try:
                    choices[exe] = describe(exe)
                except (OSError, ValueError):
                    continue
    return sorted(choices.values(), key=lambda v: (v["precision"] != "双精度",
                                                 v["precision"] != "单精度", v["path"].casefold()))


def verify(raw):
    raw = str(raw or "").strip().strip('"')
    require(raw, "请选择 MAGIC3D 可执行文件或安装目录")
    path = local(raw, file=False)
    if path.is_dir():
        choices = scan([path])
        require(choices, "此目录及常用 bin 子目录中未找到可用的 MAGIC3D 求解器")
        return choices[0]
    return describe(path)


def status():
    raw = get_magic_config()["exe"]
    try:
        return describe(raw) if raw else dict(available=False, path="", detail="仅转译和导入结果无需安装求解器")
    except (OSError, ValueError) as exc:
        return dict(available=False, path=raw, detail=str(exc))


def storage_suggestion():
    """A suggestion only. Never write to a drive selected by discovery."""
    disks = []
    for drive in _drives():
        if drive.drive.casefold() == os.environ.get("SystemDrive", "C:").casefold():
            continue
        try:
            disks.append((shutil.disk_usage(drive).free, drive))
        except OSError:
            continue
    if disks:
        free, drive = max(disks)
        return {"path": str(drive/"HPM_Data"/"magic_runs"), "free": free}
    return None
