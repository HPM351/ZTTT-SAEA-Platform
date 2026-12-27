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
    if not (0, 7, 1) <= tuple(map(int, base.split("."))) < target:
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


def check_installation(installer: Path, version: str, base_dir: Path | None = None, *,
                       prepare=False, test_bases=()):
    if (os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true"
            or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted"):
        raise RuntimeError("Installation test requires a disposable GitHub-hosted Windows runner")
    import winreg
    # The longest 0.7.1 wheel path is 139 characters. Keep room for the
    # side-by-side program backup when exercising the original NSIS build.
    def scratch():
        return tempfile.TemporaryDirectory(prefix="hp-", dir=os.environ["RUNNER_TEMP"])

    if __package__:
        from . import release_payload as payload
        from .build_patches import get_baseline, needs_uninstaller
    else:
        import release_payload as payload
        from build_patches import get_baseline, needs_uninstaller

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
            local / product, local / "HPM_Opt", local / "HPM-OPT-Lab-WeChat",
            local / "com.hpmopt.lab", roaming / "com.hpmopt.lab")):
        raise RuntimeError("Existing installation or user data found")

    def exercise(temp, baseline=None, patch=None, capture=False):
        work = Path(temp).resolve()
        target = work / payload.APP.parent
        probe = target / ("data" if baseline else "HPM_Data") / "saea_data.db"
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
                    remaining = sorted(p.name for p in target.iterdir())[:12] if target.is_dir() else []
                    raise TimeoutError(f"Incomplete uninstallation: remaining={remaining}, "
                                       f"registered={bool(read(key, 'UninstallString'))}, "
                                       f"location={bool(read(location))}")
                time.sleep(0.3)
            if any((target / item).exists() for item in ("runtime", "app", "hpm-opt-desktop.exe")):
                raise RuntimeError("Program files left after uninstall")

        def run_database(seed):
            # Use the installed interpreter and that version's real schema.
            env = dict(os.environ, DB_PATH=str(probe), HPM_DESKTOP_MODE="1",
                       HPM_DATA_DIR=str(probe.parent), HPM_SETTINGS_FILE=str(probe.parent / "settings.json"),
                       HPM_BOOTSTRAP_FILE=str(work / "bootstrap.json"))
            if not seed:
                # Exercise the same bootstrap -> saved settings -> existing DB lookup as users.
                for name in ("DB_PATH", "HPM_DATA_DIR", "HPM_SETTINGS_FILE"):
                    env.pop(name, None)
                env["HPM_BOOTSTRAP_FILE"] = str(local / "HPM_Opt/bootstrap.json")
            script = """
import sys, sqlite3, pathlib
sys.path.insert(0, sys.argv[1])
import database
assert pathlib.Path(database.DB_PATH).resolve() == pathlib.Path(sys.argv[2]).resolve()
database.init_db()
database.engine.dispose()
db = sqlite3.connect(sys.argv[2])
if sys.argv[3] == "seed":
    db.execute("INSERT INTO tasks (id, name, status) VALUES ('test_upgrade', 'saved run', 'completed')")
    db.commit()
else:
    assert db.execute("SELECT name,status FROM tasks WHERE id='test_upgrade'").fetchone() == ('saved run', 'completed')
    assert db.execute("PRAGMA quick_check").fetchone() == ('ok',)
    assert 'finished' in {r[1] for r in db.execute("PRAGMA table_info(checkpoints)")}
db.close()
"""
            subprocess.run([str(target / "runtime/python.exe"), "-B", "-X", "utf8", "-c", script,
                            str(target / "app"), str(probe), "seed" if seed else "check"],
                           env=env, check=True, timeout=120)

        if capture:
            path = get_baseline(base_dir, baseline) if baseline else installer
            install(path, baseline or version)
            snapshot = base_dir / f"uninstall-{_exe_digest(path)}.exe"
            _exe_digest(uninstaller)
            snapshot.write_bytes(uninstaller.read_bytes())
            uninstall(True)
            return
        if baseline:
            print(f"Testing upgrade {baseline} -> {version} with {(patch or installer).name}", flush=True)
            install(get_baseline(base_dir, baseline), baseline)
            if not patch:
                probe = work / "external/task-history.db"
            preserved = {
                target / "addon_selection.json": b'{"pytorch": true, "embedding": false, "keep": 1}',
                target / "data/settings.json": json.dumps({
                    "setup_completed": True, "theme": "dark", "user_field": "unchanged",
                    "db_mode": "existing", "db_path": str(probe),
                }).encode(),
                target / "data/addons/module/model.bin": b"model",
                target / "data/.env": b"TEST_VALUE=preserve",
                target / "data/backups/run/summary.json": b'{"run":42}',
                target / "data/window_state.json": b'{"x":128}',
                target / "HPM_Data/magic_runs/example/archive.dat": b"workspace-probe",
                work / "external/project.cst": b"project",
                local / "HPM_Opt/bootstrap.json": json.dumps({"data_dir": str(target / "data")}).encode(),
                local / "HPM_Opt/settings.json": b'{"legacy":"keep"}',
                local / "HPM-OPT-Lab-WeChat/binding-v2.dpapi": b"opaque-binding-probe",
            }
            for path, content in preserved.items():
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(content)
            run_database(True)
            original_db = probe.read_bytes()
            if patch:
                subprocess.run([str(patch), "--silent"], check=True, timeout=300)
                check_version(version)
                if needs_uninstaller(baseline, version):
                    expected = base_dir / f"uninstall-{_exe_digest(installer)}.exe"
                    if _exe_digest(uninstaller) != _exe_digest(expected):
                        raise RuntimeError("Patch did not install the current uninstall.exe")
            else:
                for tree in ("app", "runtime"):
                    (target / tree / "custom.txt").write_bytes(b"keep user file")
                install()
                old = list((target / ".hpm-program-backups").glob("*/app/VERSION"))
                if len(old) != 1 or old[0].read_text("utf-8-sig").strip() != baseline:
                    raise RuntimeError("The previous program directory was not preserved")
                for tree in ("app", "runtime"):
                    if ((target / tree / "custom.txt").exists()
                            or (old[0].parents[1] / tree / "custom.txt").read_bytes() != b"keep user file"):
                        raise RuntimeError("Unexpected file in new program or missing backup")
            if probe.read_bytes() != original_db:
                raise RuntimeError("Installer changed the task database")
            run_database(False)
            run_database(False)
            if baseline.startswith("0.7."):
                backups = list((probe.parent / "backups/db_upgrades").glob("*.db"))
                if len(backups) != 1:
                    raise RuntimeError("Expected exactly one pre-migration backup")
                import sqlite3
                from contextlib import closing
                with closing(sqlite3.connect(backups[0].as_uri() + "?mode=ro", uri=True)) as db:
                    if (db.execute("SELECT name FROM tasks WHERE id='test_upgrade'").fetchone() != ("saved run",)
                            or "finished" in {r[1] for r in db.execute("PRAGMA table_info(checkpoints)")}):
                        raise RuntimeError("Backup does not contain the original task and schema")
            for path, content in preserved.items():
                if path.read_bytes() != content:
                    raise RuntimeError(f"Upgrade lost user file: {path.name}")
        else:
            install()
        payload.check_app(target / "app")
        if not baseline:
            payload.check_files(target.rglob("*"), payload.ROOT, work)
        subprocess.run([str(target / "runtime/python.exe"), "-B", "-X", "utf8", str(Path(payload.__file__).resolve()),
                        "smoke", str(work), "--version", version], check=True, timeout=120)
        if baseline:
            uninstall(True)
            if any((local / name).exists() for name in ("HPM_Opt", "HPM-OPT-Lab-WeChat")):
                raise RuntimeError("Explicit removal left the local workspace or binding")
            if (work / "external/project.cst").read_bytes() != b"project":
                raise RuntimeError("Uninstall changed a file outside the installation")
            if not patch and not probe.is_file():
                raise RuntimeError("Uninstall removed the external task database")
            return
        probe.parent.mkdir(exist_ok=True)
        # Use a real empty application database, just as a first launch would create.
        empty_database = (work / "smoke-data/saea_data.db").read_bytes()
        probe.write_bytes(empty_database)
        binding = local / "HPM-OPT-Lab-WeChat/binding-v2.dpapi"
        binding.parent.mkdir(exist_ok=True, parents=True)
        binding.write_bytes(b"retain-on-ordinary-uninstall")
        uninstall(False)
        if probe.read_bytes() != empty_database or binding.read_bytes() != b"retain-on-ordinary-uninstall":
            raise RuntimeError("Ordinary uninstall lost user data or the binding")
        install()
        if probe.read_bytes() != empty_database or binding.read_bytes() != b"retain-on-ordinary-uninstall":
            raise RuntimeError("Reinstallation lost user data or the binding")
        uninstall(True)
        if binding.exists():
            raise RuntimeError("Explicit removal left the binding")

    if base_dir is not None:
        if prepare:
            sources = list(dict.fromkeys(test_bases or ("0.7.1",)))
            for base in sources:
                patch_name(base, version)
            captures = [base for base in sources if needs_uninstaller(base, version)]
            if not captures:
                return
            for baseline in (*captures, None):
                print(f"Capturing generated uninstaller for {baseline or version}", flush=True)
                with scratch() as temp:
                    exercise(temp, baseline, capture=True)
            return
        latest = json.loads((installer.parent / "latest.json").read_text(encoding="utf-8-sig"))
        patches = {entry["from_version"]: installer.parent / name
                   for name, entry in release_assets(latest, version).items() if "from_version" in entry}
        if test_bases and set(patches) != set(test_bases):
            raise RuntimeError(f"{version} patch sources differ from release plan: expected {sorted(test_bases)}, got {sorted(patches)}")
        for baseline in dict.fromkeys([*test_bases, *patches]):
            patch_name(baseline, version)
            for package in ([patches[baseline], None] if baseline in patches else [None]):
                with scratch() as temp:
                    exercise(temp, baseline, package)
    with scratch() as temp:
        exercise(temp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--folder", type=Path, default=Path("release_out"))
    parser.add_argument("--install", action="store_true", help="Exercise NSIS on a clean hosted Windows worker")
    parser.add_argument("--base-dir", type=Path, help="With --install, exercise each patch against its cached installer")
    parser.add_argument("--require-signature", action="store_true", help="Require a signed release, even for full packages")
    parser.add_argument("--prepare-uninstallers", action="store_true")
    parser.add_argument("--test-bases", default="")
    args = parser.parse_args()
    if args.prepare_uninstallers:
        if not args.base_dir or args.install or args.require_signature or not STABLE.fullmatch(args.version):
            parser.error("Prepare the required uninstallers before signing, with a baseline cache")
        exe = args.folder.resolve() / f"HPM-OPT-Lab_{args.version}_x64-setup.exe"
        check_installation(exe, args.version, args.base_dir, prepare=True,
                           test_bases=args.test_bases.split(",") if args.test_bases else [])
        raise SystemExit(0)
    exe = verify_artifacts(args.folder, args.version, require_signature=args.require_signature)
    print("Installer and patch sizes, SHA256, release URLs and manifests match")
    if args.install:
        check_installation(exe, args.version, args.base_dir, test_bases=args.test_bases.split(",") if args.test_bases else [])
        print("Install, backend startup, retention, reinstall and removal passed")
