"""Mirror a published release to Gitee from this machine, then refresh the download page.

    python tools\\mirror_gitee_local.py --version 0.7.2 [--folder DIR] [--page-only] [--skip-page]

GitHub's runners upload to Gitee at well under 1 Mbps: the installer did not get through in 300 s
on 12-15, nor in 900 s on 12-16, so the release workflow no longer tries. Run this on the maintainer's
machine after each release. It
1. fetches the published installer, patches, latest.json and SHA256SUMS.txt from GitHub and checks that they
   agree (tools\\check_release.py); a folder that already holds them is reused;
2. writes latest-gitee.json from latest.json (mirror URLs, preserving sizes, digests and signatures);
3. uploads those files to the Gitee release of the tag with tools\\sync_gitee_release.py. The
   token is the one `git push` to gitee.com already uses (Git's credential helper) unless GITEE_TOKEN
   is set; it stays in memory and in the child's environment, and is never printed;
4. verifies the public Gitee assets without a token;
5. appends the download page with both links to the existing site history, using a fast-forward push.
--page-only skips step 3 (the file was uploaded by hand on the Gitee page); --skip-page stops after
step 4. The working tree is never changed. The exit code is 0 only when every requested step passed.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
GITHUB_REPO = "HPM351/ZTTT-SAEA-Platform"
GITEE_OWNER, GITEE_REPO = "HPM-ZTTT", "ZTTT-SAEA-Platform"
PLATFORM = "windows-x86_64"

try:  # started as a script from tools\, or imported as tools.mirror_gitee_local
    import check_release
except ImportError:  # pragma: no cover
    from tools import check_release


def installer_name(version: str) -> str:
    return f"HPM-OPT-Lab_{version}_x64-setup.exe"


def gitee_manifest(latest: Dict[str, Any], tag: str) -> Dict[str, Any]:
    """URLs are host-specific. Signatures cover the same file and versions on either host."""
    def mirrored(asset):
        return {**asset, "url": f"{check_release.GITEE_RELEASES}/download/{tag}/{asset['url'].rsplit('/', 1)[-1]}"}

    entry = mirrored(latest["platforms"][PLATFORM])
    if "patches" in entry:
        entry["patches"] = [mirrored(patch) for patch in entry["patches"]]
    manifest = dict(latest)
    manifest["release_page_url"] = f"https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}/releases/tag/{tag}"
    manifest["platforms"] = {PLATFORM: entry}
    return manifest


def parse_credential(text: str) -> Optional[Tuple[str, str]]:
    """(username, password) from the output of `git credential fill`; None when no password came back.

    The password is a personal access token. Never put the return value into a log or a message.
    """
    fields = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            fields[key] = value
    if not fields.get("password"):
        return None
    return fields.get("username", ""), fields["password"]


def stored_token(repo: Path) -> str:
    """The login `git push` to gitee.com already uses, asked from Git's credential helper.

    The helper may not prompt: there is no one to answer a dialog in the middle of a release.
    """
    env = {**os.environ, "GCM_INTERACTIVE": "never", "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=gitee.com\n\n", cwd=repo, env=env,
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    found = parse_credential(done.stdout) if done.returncode == 0 else None
    return found[1] if found else ""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sync_arguments(installer: Path, folder: Path, tag: str, notes: Path, patches=()) -> list:
    """The command line of the upload. The token travels in the environment only, never in it."""
    return [sys.executable, str(TOOLS / "sync_gitee_release.py"),
            "--owner", GITEE_OWNER, "--repo", GITEE_REPO, "--tag", tag, "--name", f"HPM-OPT Lab {tag}",
            "--body-file", str(notes), "--target-branch", "master",
            "--files", str(installer), *(str(folder / name) for name in patches),
            str(folder / "SHA256SUMS.txt"), str(folder / "latest-gitee.json")]


def download(folder: Path, tag: str, names: list[str]) -> None:
    """The published files, with gh when it is signed in, otherwise from the public download addresses."""
    gh = shutil.which("gh")
    if gh:
        try:
            patterns = [part for name in names for part in ("--pattern", name)]
            subprocess.run([gh, "release", "download", tag, "--repo", GITHUB_REPO, "--dir", str(folder),
                            "--clobber", *patterns], check=True, timeout=1800)
            return
        except subprocess.CalledProcessError:  # gh is installed but not signed in
            print("   gh did not download them; using the public addresses")
    base = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/"
    for asset in names:
        request = urllib.request.Request(base + asset, headers={"User-Agent": "Mozilla/5.0"})
        with tempfile.TemporaryDirectory(dir=folder) as temporary:
            path = Path(temporary) / asset
            with urllib.request.urlopen(request, timeout=120) as answer, path.open("xb") as out:
                shutil.copyfileobj(answer, out)
            path.replace(folder / asset)


def prepare_assets(folder: Path, version: str, refresh: bool) -> list[str]:
    """Obtain only the files named by this release. A reused cache may predate the patches."""
    tag = f"v{version}"
    manifest = folder / "latest.json"
    if refresh or not manifest.is_file():
        download(folder, tag, ["latest.json"])
    latest = json.loads(manifest.read_text(encoding="utf-8-sig"))
    assets = check_release.release_assets(latest, version)
    missing = [name for name in ("SHA256SUMS.txt", *assets) if refresh or not (folder / name).is_file()]
    if missing:
        download(folder, tag, missing)
    (folder / "latest-gitee.json").write_text(json.dumps(gitee_manifest(latest, tag), ensure_ascii=False, indent=2), encoding="utf-8")
    # Preserve the old release archive. Reject stripped signatures on newer releases.
    old_release = check_release.STABLE.fullmatch(version) and tuple(map(int, version.split("."))) < (0, 7, 4)
    check_release.verify_artifacts(folder, version, require_signature=not old_release)
    return [name for name in assets if name != installer_name(version)]


def release_notes(folder: Path, tag: str) -> Path:
    """The GitHub release notes for the Gitee page; a one-line text when they cannot be read."""
    body = folder / "release_body.md"
    gh = shutil.which("gh")
    if gh:
        done = subprocess.run([gh, "release", "view", tag, "--repo", GITHUB_REPO, "--json", "body", "--jq", ".body"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if done.returncode == 0 and done.stdout.strip():
            body.write_text(done.stdout.strip() + "\n", encoding="utf-8")
            return body
    body.write_text(f"HPM-OPT Lab {tag} 正式版发布。\n", encoding="utf-8")
    return body


def mirror_matches(folder: Path, installer: Path) -> bool:
    """A successful upload process can still mean a missing or stale public attachment."""
    manifest = json.loads((folder / "latest-gitee.json").read_text(encoding="utf-8-sig"))
    assets = check_release.release_assets(manifest, manifest["version"], check_release.GITEE_RELEASES)
    base = assets[installer.name]["url"].rsplit("/", 1)[0]
    for name in (*assets, "SHA256SUMS.txt", "latest-gitee.json"):
        digest = hashlib.sha256()
        request = urllib.request.Request(f"{base}/{name}", headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(request, timeout=600) as answer:
            if name == "latest-gitee.json":
                # Hand-uploaded JSON may have different whitespace or line endings.
                if json.loads(answer.read(2 << 20).decode("utf-8-sig")) != manifest:
                    return False
                continue
            for block in iter(lambda: answer.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != sha256_of(folder / name):
            print(f"   digest mismatch for {name}")
            return False
    return True


def publish_page(page: Path, tag: str, *, mirrored: bool = True) -> str:
    """Preserve the existing site history and refuse to overwrite a concurrent update."""
    def git(*arguments: str, index: Optional[Path] = None, capture: bool = True) -> str:
        env = {**os.environ, "GIT_INDEX_FILE": str(index)} if index else None
        done = subprocess.run(["git", *arguments], cwd=ROOT, env=env, capture_output=capture, text=True, encoding="utf-8",
                              errors="replace", check=True)
        return done.stdout.strip() if capture else ""

    ref = "refs/heads/site"
    head = git("ls-remote", "--refs", "origin", ref)
    parent = head.split()[0] if head else None
    if parent:
        git("fetch", "--no-tags", "--no-write-fetch-head", "origin", ref)
    index = page.parent / "site.index"
    blob = git("hash-object", "-w", "--no-filters", str(page))
    git("read-tree", parent or "--empty", index=index)
    git("update-index", "--add", "--cacheinfo", f"100644,{blob},index.html", index=index)
    tree = git("write-tree", index=index)
    if parent and tree == git("rev-parse", f"{parent}^{{tree}}"):
        commit = parent
    else:
        parents = ["-p", parent] if parent else []
        suffix = ", with the Gitee mirror" if mirrored else ""
        commit = git("commit-tree", tree, *parents, "-m", f"Download page for {tag}{suffix}")
    git("push", "--no-follow-tags", "origin", f"{commit}:{ref}", capture=False)
    return commit


def main() -> int:
    parser = argparse.ArgumentParser(description="Mirror a published release to Gitee from this machine, then refresh the download page.")
    parser.add_argument("--version", required=True, help="the published version, for example 0.7.2")
    parser.add_argument("--folder", type=Path, help="where the published files are downloaded to or read from")
    parser.add_argument("--redownload", action="store_true", help="download the files again even if the folder has them")
    parser.add_argument("--page-only", action="store_true", help="do not upload; check the Gitee download and refresh the page")
    parser.add_argument("--skip-page", action="store_true", help="mirror and check only")
    arguments = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    version = arguments.version.strip().lstrip("vV")
    if not check_release.VERSION.fullmatch(version):
        parser.error("Invalid version")
    tag = "v" + version
    folder = (arguments.folder or Path(tempfile.gettempdir()) / "hpm-mirror" / tag).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    installer = folder / installer_name(version)

    print(f"1. the published files of {tag}")
    try:
        patches = prepare_assets(folder, version, arguments.redownload)
    except (KeyError, TypeError, ValueError, OSError, ImportError, http.client.HTTPException, subprocess.SubprocessError) as exc:
        print(f"   could not obtain or verify the published assets: {exc}")
        return 1
    print(f"   installer and {len(patches)} patch(es) verified. Installer: {installer.stat().st_size:,} bytes, {sha256_of(installer)}")

    mirrored = True
    if not arguments.page_only:
        print("2. uploading the installer, patches, checksums and manifest to the Gitee release")
        token = os.environ.get("GITEE_TOKEN", "").strip() or stored_token(ROOT)
        if not token:
            print("   no Gitee login on this machine: sign in to gitee.com once with `git push`, or set GITEE_TOKEN")
            return 1
        try:
            # the upload script only warns when a file fails; the download in step 3 is what decides
            subprocess.run(sync_arguments(installer, folder, tag, release_notes(folder, tag), patches), env={**os.environ, "GITEE_TOKEN": token},
                           check=True, timeout=3600)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"   the upload did not run: {exc}")
            return 1

    print("3. what Gitee serves without a token")
    try:
        mirrored = mirror_matches(folder, installer)
    except (OSError, ValueError, http.client.HTTPException) as exc:  # a download cut half-way raises HTTPException
        print(f"   the Gitee download failed: {exc}")
        mirrored = False
    print("   all Gitee assets verified" if mirrored else "   Gitee assets are missing or differ")

    if arguments.skip_page:
        return 0 if mirrored else 1
    if not mirrored:
        print("4. the download page is left as it is: it keeps the GitHub link only")
        return 1
    print("4. the download page with both links")
    with tempfile.TemporaryDirectory(prefix="hpm-page-") as temporary:
        page = Path(temporary) / "index.html"
        try:
            subprocess.run([sys.executable, str(TOOLS / "build_download_page.py"), "--latest", str(folder / "latest.json"),
                            "--gitee-latest", str(folder / "latest-gitee.json"), "--gitee-ok", "true", "--out", str(page)],
                           check=True, timeout=120)
            commit = publish_page(page, tag)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"   the page was not published: {exc}")
            return 1
    print(f"   pushed to the site branch as {commit[:7]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
