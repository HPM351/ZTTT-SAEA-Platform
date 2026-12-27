"""Create standalone Windows patches by comparing the actual NSIS payloads."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.request
import zipfile

if __package__:
    from . import update_signing as signing
else:
    import update_signing as signing

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = "windows-x86_64"
GITHUB = "https://github.com/HPM351/ZTTT-SAEA-Platform/releases/download"
GITEE = "https://gitee.com/HPM-ZTTT/ZTTT-SAEA-Platform/releases/download"
SHELL = "hpm-opt-desktop.exe"
# These releases predate the signing key. Never accept an alternate build for them.
LEGACY = {
    "0.7.1": "9f9c1b6743a4b0ab53f0b187e3fbe39d4a95bdfcd8dcf705876963dc6ef48e00",
    "0.7.2": "794163ba2db8f281e7d570cf380380a6bc5946a17f1ec3c09d8cf9f3d9b34e2f",
    "0.7.3": "8157a9c682adce27599695f5462cbe5c5f63bbb5837d9a21d41bd5466598f7c9",
}

# Patches before HPM_Data could carry the original NSIS uninstall.exe across
# many app versions. Only these known files can be *replaced*, never executed
# or used to identify the app version. The direct pair is also captured in CI.
PRE_WORKSPACE_UNINSTALLERS = (
    ("0.7.0", "313cf56916e12af8303c40118ce9a8f15bc3253d12a3cd76f068077c368a9bea"),  # early desktop build
    ("0.7.1", "56676801cfad399669d2f849ff46fc7a78fb07b3b062ddd873171eb36707ac37"),
    ("0.7.1", "7a79c888eb05a927eaa87f95e195d0bc743568cc0b665710eb83c2a55ac39236"),  # early desktop build
    ("0.7.2", "2246356b1c95992a9182c110ecbf49bd2fe89d7b2b6eab6fcabeb74836b6700c"),
    ("0.7.3", "251ec0cbb933c1cf0a74afe0fbd02c0dd392a10572af59d954eda9ce31c537db"),
    ("0.7.4", "1dd060ce47bb1a966e49dd0edbc704c06c3267ce5601ebfe201c3bd50ba7d8cf"),
    ("0.7.5", "9a10d224ae97e8e63de715bab76deb5ed3b7f10e3c271c4e44d9c114e5be94e9"),
    ("0.8.0", "8d8d0e4c7fc60dcbcbe16ea5a656adbb8cdecdf6e26034d210d043d1763b91ed"),
    ("0.8.1", "bcd2e5fc04b122fff08049c12a4fc780ff4ffc8b64a19aa0375da382292e020b"),
    ("0.9.0", "03e42b77d08674bd5fd6ff539c5a4aeb46f059485d100a71c96d9cbd561e1d81"),
    ("0.9.1", "804b14108e5a5b74ecbfe567e3b9f141e1695784202005b96b3aec019d3a25b5"),
    ("0.9.2", "3cb8ad15c7186fd9e2302adc08db535a50e361f1d5ceda3623bdd1de0a2d3ac5"),
    ("0.9.3", "ff2578938dc7024e9549d1bf34ef94a8ea7270d9b4d2bd3e5ad503a137fe9f0b"),
    ("1.0.0", "39e89171f96b47b062600825421debf44b0c0b84452281c616c5c5cbdd1ee1dd"),
    ("1.0.1", "eac462910d61fdbbdce6d199ee1f06deafacb6acafaed40da1f0b8f47c48aa60"),
)


def version_tuple(version):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version):
        raise ValueError(f"Expected a stable release, got {version!r}")
    return tuple(map(int, version.split(".")))


def needs_uninstaller(source, version):
    # Changes to which folders uninstall manages require a new uninstaller.
    return source == "0.7.1" or version_tuple(source) < (1, 0, 2) <= version_tuple(version)


def validate_versions(version, bases):
    target = version_tuple(version)
    if len(set(bases)) != len(bases):
        raise ValueError("Repeated patch base")
    for base in bases:
        if not (0, 7, 1) <= version_tuple(base) < target:
            raise ValueError(f"Unsupported patch transition {base} -> {version}")


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def installer_name(version):
    return f"HPM-OPT-Lab_{version}_x64-setup.exe"


def download(url, path):
    with tempfile.TemporaryDirectory(dir=path.parent) as scratch:
        tmp = Path(scratch) / "download"
        with urllib.request.urlopen(url, timeout=180) as src, tmp.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        tmp.replace(path)


def get_baseline(cache, version):
    version_tuple(version)
    folder = cache / f"v{version}"
    folder.mkdir(parents=True, exist_ok=True)
    url = f"{GITHUB}/v{version}"
    name = installer_name(version)
    manifest_path = folder / "latest.json"
    if not manifest_path.exists():
        download(f"{url}/latest.json", manifest_path)
    manifest = json.loads(manifest_path.read_text("utf-8-sig"))
    entry = manifest["platforms"][PLATFORM]
    if manifest["version"] != version or entry["url"] != f"{url}/{name}" or "from_version" in entry:
        raise ValueError("Wrong baseline manifest")
    if version in LEGACY:
        if LEGACY[version] != entry["sha256"]:
            raise ValueError("Unexpected legacy installer hash")
    else:
        signing.verify_entry(entry, version)
    installer = folder / name
    if not installer.exists():
        download(f"{url}/{name}", installer)
    if installer.stat().st_size != entry["size"] or digest(installer) != entry["sha256"]:
        raise ValueError(f"Baseline differs from the official installer: {installer}")
    return installer


def validate_path(name):
    # Keep this in sync with Patch.cs. Never admit an arbitrary uninstall.exe
    # from the application tree. Only the separately captured pair is eligible.
    if name != SHELL and not name.startswith(("app/", "runtime/")):
        raise ValueError(f"Not a managed file: {name}")
    if re.search(r'[\\:*?"<>|\x00-\x1f]', name) or any(
        not part or part.endswith((".", " ")) or re.fullmatch(
            r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", part, re.I)
        for part in name.split("/")
    ):
        raise ValueError(f"Unsafe Windows path: {name}")


def inventory(root, version):
    if (root / "app/VERSION").read_text("utf-8-sig").strip() != version:
        raise ValueError("Wrong version in extracted payload")
    table, names = {}, set()
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Linked payload: {name}")
        if not path.is_file():
            continue
        validate_path(name)
        if name.casefold() in names:
            raise ValueError("Case-insensitive file collision")
        names.add(name.casefold())
        table[name] = digest(path)
    for required in (SHELL, "app/main.py", "app/dist/index.html", "runtime/python.exe", "app/VERSION"):
        if required not in table:
            raise ValueError(f"Missing {required} in installer")
    return table


def extract(exe, dest, version, seven_zip):
    subprocess.run([seven_zip, "x", "-y", "-bd", "-bso0", f"-o{dest}", str(exe),
                    SHELL, "app/*", "runtime/*"], check=True, timeout=300)
    return inventory(dest, version)


def make_payload(before, after, new_root, source, version, archive, *, uninstallers=None):
    # The public feed enforces its own minimum baseline via validate_versions.
    # A separately verified local transition can use an older source.
    if version_tuple(source) >= version_tuple(version):
        raise ValueError("Patches must upgrade the installed version")
    replace_uninstaller = needs_uninstaller(source, version)
    if replace_uninstaller:
        if not uninstallers:
            raise ValueError(f"{source} -> {version} requires the hosted NSIS uninstaller pair")
        old_uninstaller, replacement = uninstallers
        eligible = [digest(old_uninstaller)]
        if version_tuple(version) >= (1, 0, 2):
            eligible.extend(h for base, h in PRE_WORKSPACE_UNINSTALLERS
                            if version_tuple(base) <= version_tuple(source))
        before = {**before, "uninstall.exe": ",".join(dict.fromkeys(eligible))}
        after = {**after, "uninstall.exe": digest(replacement)}
        if after["uninstall.exe"] in eligible:
            raise ValueError("The workspace-aware uninstaller was not replaced")
    all_paths = sorted(before.keys() | after.keys())
    if len({p.casefold() for p in all_paths}) != len(all_paths):
        raise ValueError("Cannot patch a case-only rename")
    changes, stable = [], []
    fingerprint = hashlib.sha256()
    for name in all_paths:
        if not (replace_uninstaller and name == "uninstall.exe"):
            validate_path(name)
        if name != SHELL and before.get(name) == after.get(name):
            # Chroma can write to its own copy of the bundled index on first use.
            if not name.startswith("app/knowledge/kb_data/"):
                stable.append(name)
                fingerprint.update(bytes.fromhex(before[name]))
        else:
            changes.append(name)
    if "app/VERSION" not in changes:
        raise ValueError("Version file has not changed")
    # Removing the old entry point protects it against concurrent starts. Install
    # the new one last. The registration version changes only after verification.
    changes.sort(key=lambda p: (p == SHELL, p == "app/VERSION", p))
    lines = [source, version, fingerprint.hexdigest()]
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as out:
        out.writestr("stable", "\n".join(stable).encode("utf-8"))
        for i, name in enumerate(changes):
            if name in after:
                path = replacement if replace_uninstaller and name == "uninstall.exe" else new_root / name
                content = path.read_bytes()
                if hashlib.sha256(content).hexdigest() != after[name]:
                    raise ValueError("File changed while packaging")
                out.writestr(str(i), content)
            lines.append("\t".join((name, before.get(name, "-"), after.get(name, "-"))))
        out.writestr("manifest", "\n".join(lines).encode("utf-8"))
    return len(changes)


def compile_patch(payload, output, *, test=False):
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    flags = ["/define:PATCH_TEST", "/target:exe"] if test else ["/target:winexe"]
    subprocess.run([str(csc), "/nologo", "/platform:x64", "/optimize+", "/codepage:65001",
                    "/r:System.IO.Compression.dll", "/r:System.Windows.Forms.dll", *flags,
                    f"/win32icon:{ROOT / 'desktop/src-tauri/icons/icon.ico'}",
                    f"/resource:{payload},payload", f"/out:{output}",
                    str(ROOT / "desktop/updater/Patch.cs")], check=True, timeout=120)


def build(args):
    version = args.version
    bases = args.from_versions.split(",") if args.from_versions else []
    validate_versions(version, bases)
    key = signing.signing_key(os.environ.pop(signing.KEY_ENV, None), ci=os.getenv("GITHUB_ACTIONS") == "true")
    seven_zip = args.seven_zip or shutil.which("7z")
    if bases and not seven_zip:
        raise ValueError("Use --seven-zip with the path to 7z.exe")
    folder = args.output.resolve()
    installer = folder / installer_name(version)
    size, sha = installer.stat().st_size, digest(installer)
    manifests = []
    for file, host in (("latest.json", GITHUB), ("latest-gitee.json", GITEE)):
        manifest = json.loads((folder / file).read_text("utf-8-sig"))
        entry = manifest["platforms"][PLATFORM]
        if (manifest["version"] != version or entry["url"] != f"{host}/v{version}/{installer.name}"
                or entry["size"] != size or entry["sha256"] != sha or "from_version" in entry):
            raise ValueError(f"{file} does not match the target installer")
        entry["patches"] = []
        signing.sign_entry(key, entry, version)
        manifests.append((file, host, manifest))
    sums = [f"{sha}  {installer.name}"]
    with tempfile.TemporaryDirectory(prefix="hp-") as temp:
        work = Path(temp)
        target = work / "new"
        if bases:
            after = extract(installer, target, version, seven_zip)
        for base in bases:
            exe = get_baseline(args.base_dir or work / "bases", base)
            before = extract(exe, work / base, base, seven_zip)
            payload = work / f"{base}.zip"
            pair = None
            if needs_uninstaller(base, version):
                if not args.base_dir or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted":
                    raise ValueError("This transition requires generated uninstallers on the release runner")
                pair = [args.base_dir / f"uninstall-{digest(exe)}.exe", args.base_dir / f"uninstall-{sha}.exe"]
            count = make_payload(before, after, target, base, version, payload, uninstallers=pair)
            name = f"HPM-OPT-Lab_{base}_to_{version}_x64-patch.exe"
            patch = work / name
            compile_patch(payload, patch)
            if patch.stat().st_size * 10 >= size * 7:
                print(f"Skipping {base}: patch is too close to full size")
                continue
            info = dict(from_version=base, sha256=digest(patch), size=patch.stat().st_size)
            signing.sign_entry(key, info, version)
            for _, host, manifest in manifests:
                manifest["platforms"][PLATFORM]["patches"].append(dict(info, url=f"{host}/v{version}/{name}"))
            sums.append(f"{info['sha256']}  {name}")
            shutil.copyfile(patch, folder / name)
            print(f"{name}: {count} operations, {info['size']:,} bytes")
    for file, _, manifest in manifests:
        (folder / file).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (folder / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--from-versions", required=True, help="Comma-separated stable versions, oldest first")
    parser.add_argument("--base-dir", type=Path, help="Cache matching vX.Y.Z/installer and latest.json")
    parser.add_argument("--seven-zip")
    build(parser.parse_args())
