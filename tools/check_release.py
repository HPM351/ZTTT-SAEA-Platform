"""Verify local release artifacts. Native installation is restricted to a clean hosted Windows runner."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time


def verify_artifacts(folder: Path, version: str) -> Path:
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", version):
        raise ValueError("Invalid release version")
    name = f"HPM-OPT-Lab_{version}_x64-setup.exe"
    installer = folder / name
    digest = hashlib.sha256()
    with installer.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Expected a Windows installer")
        stream.seek(0)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    sha = digest.hexdigest()
    sums = (folder / "SHA256SUMS.txt").read_text(encoding="utf-8-sig").strip()
    if sums != f"{sha}  {name}":
        raise ValueError("Installer does not match SHA256SUMS.txt")
    for file, host in (("latest.json", "github.com/HPM351"), ("latest-gitee.json", "gitee.com/HPM-ZTTT")):
        manifest = json.loads((folder / file).read_text(encoding="utf-8-sig"))
        releases = f"https://{host}/ZTTT-SAEA-Platform/releases"
        if (manifest["version"] != version or manifest["release_page_url"] != f"{releases}/tag/v{version}"
                or manifest["platforms"]["windows-x86_64"] != {
                    "url": f"{releases}/download/v{version}/{name}", "size": installer.stat().st_size, "sha256": sha
                }):
            raise ValueError(f"Installer does not match {file}")
    return installer.resolve()


def check_installation(installer: Path, version: str):
    if (os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise RuntimeError("Installation test requires a disposable GitHub-hosted Windows runner")
    import winreg
    import release_payload as payload

    product = "HPM-OPT Lab"
    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall" + "\\" + product
    location = r"Software\hpmopt" + "\\" + product

    def read(key_name, name=""):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_name) as handle:
                return winreg.QueryValueEx(handle, name)[0]
        except FileNotFoundError:
            return None

    local, roaming = Path(os.environ["LOCALAPPDATA"]), Path(os.environ["APPDATA"])
    if read(location) or read(key, "UninstallString") or any(p.exists() for p in (
            local / product, local / "HPM_Opt", local / "com.hpmopt.lab", roaming / "com.hpmopt.lab")):
        raise RuntimeError("Existing installation or user data found")

    with tempfile.TemporaryDirectory(prefix="hpm-") as temp:
        work = Path(temp).resolve()
        target = work / payload.APP.parent
        probe = target / "data/saea_data.db"
        uninstaller = target / "uninstall.exe"

        def install():
            # NSIS requires the unquoted /D argument last, even for paths containing spaces.
            subprocess.run(f'"{installer}" /S /NS /D={target}', check=True, timeout=300)
            if (read(location) != str(target) or read(key, "DisplayVersion") != version
                    or not uninstaller.is_file() or not (target / "hpm-opt-desktop.exe").is_file()):
                raise RuntimeError("Installation location, version or Windows registration mismatch")

        def uninstall(delete_data):
            if read(location) != str(target) or uninstaller.resolve().parent != target:
                raise RuntimeError("Unexpected uninstaller location")
            args = [str(uninstaller), "/S"] + (["/DELETEAPPDATA"] if delete_data else [])
            subprocess.run(args, check=True, timeout=180)
            # NSIS relaunches its uninstaller from a temporary copy.
            deadline = time.monotonic() + 180
            while (read(key, "UninstallString") or uninstaller.exists()
                   or (delete_data and (target.exists() or read(location)))):
                if time.monotonic() > deadline:
                    raise TimeoutError("Incomplete uninstallation")
                time.sleep(0.3)
            if any((target / item).exists() for item in ("runtime", "app", "hpm-opt-desktop.exe")):
                raise RuntimeError("Program files left after uninstall")

        install()
        payload.check_app(target / "app")
        payload.check_files(target.rglob("*"), payload.ROOT, work)
        subprocess.run([str(target / "runtime/python.exe"), "-B", "-X", "utf8", str(Path(payload.__file__).resolve()),
                        "smoke", str(work), "--version", version], check=True, timeout=120)
        probe.parent.mkdir(exist_ok=True)
        # Use a real empty application database, just as a first launch would create.
        empty_database = (work / "smoke-data/saea_data.db").read_bytes()
        probe.write_bytes(empty_database)
        uninstall(False)
        if probe.read_bytes() != empty_database:
            raise RuntimeError("Ordinary uninstall lost user data")
        install()
        if probe.read_bytes() != empty_database:
            raise RuntimeError("Reinstallation lost user data")
        uninstall(True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--folder", type=Path, default=Path("release_out"))
    parser.add_argument("--install", action="store_true", help="Exercise NSIS on a clean hosted Windows worker")
    args = parser.parse_args()
    exe = verify_artifacts(args.folder, args.version)
    print("Installer size, SHA256, release URLs and manifests match")
    if args.install:
        check_installation(exe, args.version)
        print("Install, backend startup, retention, reinstall and removal passed")
