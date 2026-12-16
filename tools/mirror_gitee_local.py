"""Mirror a published release to Gitee from this machine, then refresh the download page.

    python tools\\mirror_gitee_local.py --version 0.7.2 [--folder DIR] [--page-only] [--skip-page]

GitHub's runners upload to Gitee at well under 1 Mbps: the installer did not get through in 300 s
on 12-15, nor in 900 s on 12-16, so the release workflow no longer tries. Run this on the maintainer's
machine after each release. It
1. fetches the published installer, latest.json and SHA256SUMS.txt from GitHub and checks that they
   agree (tools\\check_release.py); a folder that already holds them is reused;
2. writes latest-gitee.json from latest.json (same digest and size, the two Gitee addresses);
3. uploads the three files to the Gitee release of the tag with tools\\sync_gitee_release.py. The
   token is the one `git push` to gitee.com already uses (Git's credential helper) unless GITEE_TOKEN
   is set; it stays in memory and in the child's environment, and is never printed;
4. downloads the installer back from Gitee without a token and compares the digest;
5. renders the download page with both links and force-pushes it to the `site` branch, the way the
   workflow does.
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
MANIFESTS = ("latest.json", "latest-gitee.json")

try:  # started as a script from tools\, or imported as tools.mirror_gitee_local
    import check_release
except ImportError:  # pragma: no cover
    from tools import check_release


def installer_name(version: str) -> str:
    return f"HPM-OPT-Lab_{version}_x64-setup.exe"


def gitee_manifest(latest: Dict[str, Any], tag: str) -> Dict[str, Any]:
    """latest-gitee.json is latest.json with the two Gitee addresses; digest and size are the published file's."""
    entry = dict(latest["platforms"][PLATFORM])
    entry["url"] = f"https://gitee.com/{GITEE_OWNER}/{GITEE_REPO}/releases/download/{tag}/{entry['url'].rsplit('/', 1)[-1]}"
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


def sync_arguments(installer: Path, folder: Path, tag: str, notes: Path) -> list:
    """The command line of the upload. The token travels in the environment only, never in it."""
    return [sys.executable, str(TOOLS / "sync_gitee_release.py"),
            "--owner", GITEE_OWNER, "--repo", GITEE_REPO, "--tag", tag, "--name", f"HPM-OPT Lab {tag}",
            "--body-file", str(notes), "--target-branch", "master",
            "--files", str(installer), str(folder / "latest-gitee.json"), str(folder / "SHA256SUMS.txt")]


def download(folder: Path, tag: str, name: str) -> None:
    """The published files, with gh when it is signed in, otherwise from the public download addresses."""
    gh = shutil.which("gh")
    if gh:
        try:
            subprocess.run([gh, "release", "download", tag, "--repo", GITHUB_REPO, "--dir", str(folder), "--clobber"], check=True, timeout=1800)
            return
        except subprocess.CalledProcessError:  # gh is installed but not signed in
            print("   gh did not download them; using the public addresses")
    base = f"https://github.com/{GITHUB_REPO}/releases/download/{tag}/"
    for asset in ("latest.json", "SHA256SUMS.txt", name):
        request = urllib.request.Request(base + asset, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=120) as answer, open(folder / asset, "wb") as out:
            shutil.copyfileobj(answer, out)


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
    """Download the installer from the Gitee address in latest-gitee.json without a token; same digest or not."""
    entry = json.loads((folder / "latest-gitee.json").read_text(encoding="utf-8-sig"))["platforms"][PLATFORM]
    digest = hashlib.sha256()
    request = urllib.request.Request(entry["url"], headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=600) as answer:
        for block in iter(lambda: answer.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest() == str(entry["sha256"]).lower() == sha256_of(installer)


def publish_page(page: Path, tag: str) -> str:
    """`site` is an orphan branch that holds nothing but index.html: built with git plumbing, force-pushed to origin."""
    def git(*arguments: str, index: Optional[Path] = None, capture: bool = True) -> str:
        env = {**os.environ, "GIT_INDEX_FILE": str(index)} if index else None
        done = subprocess.run(["git", *arguments], cwd=ROOT, env=env, capture_output=capture, text=True, encoding="utf-8",
                              errors="replace", check=True)
        return done.stdout.strip() if capture else ""

    index = page.parent / "site.index"
    blob = git("hash-object", "-w", "--no-filters", str(page))
    git("read-tree", "--empty", index=index)
    git("update-index", "--add", "--cacheinfo", f"100644,{blob},index.html", index=index)
    tree = git("write-tree", index=index)
    commit = git("commit-tree", tree, "-m", f"Download page for {tag}, with the Gitee mirror")
    git("push", "origin", f"{commit}:refs/heads/site", "--force", capture=False)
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
    tag = "v" + version
    folder = (arguments.folder or Path(tempfile.gettempdir()) / "hpm-mirror" / tag).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    installer = folder / installer_name(version)

    print(f"1. the published files of {tag}")
    if arguments.redownload or not (installer.is_file() and (folder / "latest.json").is_file() and (folder / "SHA256SUMS.txt").is_file()):
        try:
            download(folder, tag, installer.name)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"   could not download them from GitHub: {exc}")
            return 1
    else:
        print(f"   using the files already in {folder}")
    try:
        latest = json.loads((folder / "latest.json").read_text(encoding="utf-8-sig"))
        (folder / "latest-gitee.json").write_text(json.dumps(gitee_manifest(latest, tag), ensure_ascii=False, indent=2), encoding="utf-8")
        check_release.verify_artifacts(folder, version)
    except (KeyError, ValueError, OSError) as exc:
        print(f"   the downloaded files do not agree with each other: {exc}")
        return 1
    print(f"   installer, SHA256SUMS.txt and the two manifests agree: {installer.stat().st_size:,} bytes, {sha256_of(installer)}")

    mirrored = True
    if not arguments.page_only:
        print("2. uploading the installer and the two manifests to the Gitee release")
        token = os.environ.get("GITEE_TOKEN", "").strip() or stored_token(ROOT)
        if not token:
            print("   no Gitee login on this machine: sign in to gitee.com once with `git push`, or set GITEE_TOKEN")
            return 1
        try:
            # the upload script only warns when a file fails; the download in step 3 is what decides
            subprocess.run(sync_arguments(installer, folder, tag, release_notes(folder, tag)), env={**os.environ, "GITEE_TOKEN": token},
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
    print("   the installer on Gitee has the published digest" if mirrored else "   the installer on Gitee is missing or differs")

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
