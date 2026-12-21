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

PLATFORM = "windows-x86_64"
GITHUB_RELEASES = "https://github.com/HPM351/ZTTT-SAEA-Platform/releases"
GITEE_RELEASES = "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?")
STABLE = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def patch_name(base: str, version: str) -> str:
    """Constrain both versions before using any manifest field in a local path."""
    if not STABLE.fullmatch(version) or not isinstance(base, str) or not STABLE.fullmatch(base):
        raise ValueError("Invalid patch version")
    target = tuple(map(int, version.split(".")))
    if not (0, 7, 2) <= tuple(map(int, base.split("."))) < target:
        raise ValueError("Unsupported patch baseline")
    return f"HPM-OPT-Lab_{base}_to_{version}_x64-patch.exe"


def release_assets(manifest: dict, version: str, releases: str = GITHUB_RELEASES) -> dict[str, dict]:
    """Enumerate only canonical EXE names, even for an unverified remote manifest."""
    if not VERSION.fullmatch(version):
        raise ValueError("Invalid release version")
    if (manifest["version"] != version or manifest["release_page_url"] != f"{releases}/tag/v{version}"):
        raise ValueError("Wrong version or release page")
    full = manifest["platforms"][PLATFORM]
    if not isinstance(full, dict) or set(full) - {"url", "size", "sha256", "signature", "patches"}:
        raise ValueError("Invalid installer metadata")
    assets = {f"HPM-OPT-Lab_{version}_x64-setup.exe": full}
    patches = full.get("patches", [])
    if not isinstance(patches, list) or ("patches" in full and not full.get("signature")):
        raise ValueError("Invalid patches or missing installer signature")
    for patch in patches:
        if not isinstance(patch, dict) or set(patch) != {"from_version", "url", "size", "sha256", "signature"}:
            raise ValueError("Invalid patch metadata")
        name = patch_name(patch["from_version"], version)
        if name in assets:
            raise ValueError("Duplicate patch baseline")
        assets[name] = patch
    for name, asset in assets.items():
        if (asset.get("url") != f"{releases}/download/v{version}/{name}"
                or type(asset.get("size")) is not int or asset["size"] <= 0
                or not isinstance(asset.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", asset["sha256"])):
            raise ValueError(f"Invalid release URL, size or digest for {name}")
    return assets


def _verify_signature(entry: dict, version: str) -> None:
    # Old full-only releases predate signing and do not need cryptography.
    if __package__:
        from .update_signing import verify_entry
    else:
        from update_signing import verify_entry
    verify_entry(entry, version)


def _exe_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError(f"Expected a Windows executable: {path.name}")
        stream.seek(0)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_artifacts(folder: Path, version: str, *, require_signature: bool = False) -> Path:
    def load(filename, site):
        try:
            return release_assets(json.loads((folder / filename).read_text(encoding="utf-8-sig")), version, site)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Invalid {filename}: {exc}") from exc

    assets = load("latest.json", GITHUB_RELEASES)
    sums = (folder / "SHA256SUMS.txt").read_text(encoding="utf-8-sig").splitlines()
    expected = []
    for name, entry in assets.items():
        path = folder / name
        digest = _exe_digest(path)
        expected.append(f"{digest}  {name}")
        if path.stat().st_size != entry["size"] or digest != entry["sha256"]:
            raise ValueError(f"{name} does not match latest.json and SHA256SUMS.txt")
        if require_signature or "signature" in entry:
            if not entry.get("signature"):
                raise ValueError(f"Missing signature for {name}")
            _verify_signature(entry, version)
    if sorted(sums) != sorted(expected):
        raise ValueError("Executables do not match SHA256SUMS.txt")
    mirror = load("latest-gitee.json", GITEE_RELEASES)
    if assets.keys() != mirror.keys():
        raise ValueError("Asset lists differ in latest.json and latest-gitee.json")
    for name, entry in assets.items():
        if any(entry.get(key) != mirror[name].get(key) for key in ("size", "sha256", "signature")):
            raise ValueError(f"{name} does not match latest-gitee.json")
    return (folder / next(iter(assets))).resolve()


def check_installation(installer: Path, version: str, base_dir: Path | None = None):
    if (os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise RuntimeError("Installation test requires a disposable GitHub-hosted Windows runner")
    import winreg
    if __package__:
        from . import release_payload as payload
        from .build_patches import get_baseline
    else:
        import release_payload as payload
        from build_patches import get_baseline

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

    def exercise(temp, baseline=None, patch=None):
        work = Path(temp).resolve()
        target = work / payload.APP.parent
        probe = target / "data/saea_data.db"
        uninstaller = target / "uninstall.exe"

        def check_version(expected):
            if (read(location) != str(target) or read(key, "DisplayVersion") != expected
                    or (target / "app/VERSION").read_text(encoding="utf-8-sig").strip() != expected
                    or not uninstaller.is_file() or not (target / "hpm-opt-desktop.exe").is_file()):
                raise RuntimeError("Installation location, version or Windows registration mismatch")

        def install(path=installer, expected=version):
            # NSIS requires the unquoted /D argument last, even for paths containing spaces.
            subprocess.run(f'"{path}" /S /NS /D={target}', check=True, timeout=300)
            check_version(expected)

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

        if baseline:
            print(f"Testing upgrade {baseline} -> {version} with {patch.name}")
            install(get_baseline(base_dir, baseline), baseline)
            sentinel = target / "data/sentinel"
            sentinel.parent.mkdir(exist_ok=True)
            sentinel.write_bytes(b"preserve me")
            subprocess.run([str(patch), "--silent"], check=True, timeout=300)
            check_version(version)
            if sentinel.read_bytes() != b"preserve me":
                raise RuntimeError("Upgrade lost user data")
        else:
            install()
        payload.check_app(target / "app")
        if not baseline:
            payload.check_files(target.rglob("*"), payload.ROOT, work)
        subprocess.run([str(target / "runtime/python.exe"), "-B", "-X", "utf8", str(Path(payload.__file__).resolve()),
                        "smoke", str(work), "--version", version], check=True, timeout=120)
        if baseline:
            uninstall(True)
            return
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

    if base_dir is not None:
        latest = json.loads((installer.parent / "latest.json").read_text(encoding="utf-8-sig"))
        for name, entry in release_assets(latest, version).items():
            if "from_version" in entry:
                with tempfile.TemporaryDirectory(prefix="hpm-upgrade-") as temp:
                    exercise(temp, entry["from_version"], installer.parent / name)
    with tempfile.TemporaryDirectory(prefix="hpm-") as temp:
        exercise(temp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--folder", type=Path, default=Path("release_out"))
    parser.add_argument("--install", action="store_true", help="Exercise NSIS on a clean hosted Windows worker")
    parser.add_argument("--base-dir", type=Path, help="With --install, exercise each patch against its cached installer")
    parser.add_argument("--require-signature", action="store_true", help="Require a signed release, even for full packages")
    args = parser.parse_args()
    exe = verify_artifacts(args.folder, args.version, require_signature=args.require_signature)
    print("Installer and patch sizes, SHA256, release URLs and manifests match")
    if args.install:
        check_installation(exe, args.version, args.base_dir)
        print("Install, backend startup, retention, reinstall and removal passed")
