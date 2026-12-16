"""Sync a built HPM-OPT Lab desktop release to Gitee Releases via Gitee Open API v5.

Stdlib-only so it runs cleanly on GitHub Actions `windows-latest` without extra pip installs.
Requires environment variable `GITEE_TOKEN` (a Gitee personal access token with `projects` scope).
If `GITEE_TOKEN` is unset, exits 0 with a setup hint so the primary GitHub Release still succeeds.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

GITEE_API_BASE = "https://gitee.com/api/v5"


def _api_json(
    method: str,
    url: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    data = None
    headers = {
        "User-Agent": "HPM-OPT-Lab-Release-Sync",
        "Accept": "application/json",
    }
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _upload_multipart(
    url: str,
    token: str,
    file_path: Path,
    # 12-15 发版时 95.9 MB 的安装包在 300 秒内没传完（只警告，下载页因此只放了 GitHub 链接），12-16 放宽到 900 秒
    timeout: float = 900.0,
) -> Dict[str, Any]:
    boundary = f"----HpmOptBoundary{uuid.uuid4().hex}"
    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    file_bytes = file_path.read_bytes()

    parts: List[bytes] = [
        f"--{boundary}\r\n".encode("utf-8"),
        b'Content-Disposition: form-data; name="access_token"\r\n\r\n',
        token.encode("utf-8"),
        b"\r\n",
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'.encode("utf-8"),
        f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"),
        file_bytes,
        b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": "HPM-OPT-Lab-Release-Sync",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def find_release_by_tag(owner: str, repo: str, tag: str, token: str) -> Optional[Dict[str, Any]]:
    encoded_tag = urllib.parse.quote(tag, safe="")
    url = f"{GITEE_API_BASE}/repos/{owner}/{repo}/releases/tags/{encoded_tag}?access_token={urllib.parse.quote(token)}"
    try:
        return _api_json("GET", url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def create_or_update_release(
    owner: str,
    repo: str,
    tag: str,
    name: str,
    body: str,
    target_commitish: str,
    token: str,
) -> Dict[str, Any]:
    existing = find_release_by_tag(owner, repo, tag, token)
    if existing and existing.get("id"):
        rel_id = existing["id"]
        print(f"[Gitee] Updating existing release #{rel_id} ({tag})...")
        url = f"{GITEE_API_BASE}/repos/{owner}/{repo}/releases/{rel_id}"
        return _api_json(
            "PATCH",
            url,
            {
                "access_token": token,
                "tag_name": tag,
                "name": name,
                "body": body,
                "prerelease": False,
            },
        )

    print(f"[Gitee] Creating new release {tag} on {owner}/{repo} (branch={target_commitish})...")
    url = f"{GITEE_API_BASE}/repos/{owner}/{repo}/releases"
    return _api_json(
        "POST",
        url,
        {
            "access_token": token,
            "tag_name": tag,
            "name": name,
            "body": body,
            "prerelease": False,
            "target_commitish": target_commitish,
        },
    )


def list_attachments(owner: str, repo: str, release_id: int, token: str) -> List[Dict[str, Any]]:
    url = (
        f"{GITEE_API_BASE}/repos/{owner}/{repo}/releases/{release_id}/attach_files"
        f"?access_token={urllib.parse.quote(token)}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "HPM-OPT-Lab-Release-Sync"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return data if isinstance(data, list) else []
    except Exception:
        return []


def delete_attachment(owner: str, repo: str, release_id: int, attach_id: int, token: str) -> None:
    url = (
        f"{GITEE_API_BASE}/repos/{owner}/{repo}/releases/{release_id}/attach_files/{attach_id}"
        f"?access_token={urllib.parse.quote(token)}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "HPM-OPT-Lab-Release-Sync"}, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=20.0):
            pass
    except Exception as exc:
        print(f"[Gitee] Warning: failed to remove old attachment #{attach_id}: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Mirror a built release to Gitee Releases.")
    parser.add_argument("--owner", default="HPM-ZTTT")
    parser.add_argument("--repo", default="ZTTT-SAEA-Platform")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--name", default="")
    parser.add_argument("--body-file", default="")
    parser.add_argument("--target-branch", default="master")
    parser.add_argument("--files", nargs="+", required=True)
    args = parser.parse_args()

    token = os.getenv("GITEE_TOKEN", "").strip()
    if not token:
        print(
            "[Gitee] GITEE_TOKEN secret is not configured in GitHub Actions; skipping Gitee mirror.\n"
            "[Gitee] To enable automatic Gitee Releases sync, add GITEE_TOKEN under GitHub Repo -> Settings -> Secrets and variables -> Actions."
        )
        return 0

    body = f"HPM-OPT Lab {args.tag} 正式版发布。"
    if args.body_file and Path(args.body_file).is_file():
        body = Path(args.body_file).read_text(encoding="utf-8-sig").strip() or body

    release_name = args.name or f"HPM-OPT Lab {args.tag}"
    try:
        release = create_or_update_release(
            owner=args.owner,
            repo=args.repo,
            tag=args.tag,
            name=release_name,
            body=body,
            target_commitish=args.target_branch,
            token=token,
        )
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        print(f"[Gitee] Failed to create/update release (HTTP {exc.code}): {err_body}", file=sys.stderr)
        return 0

    rel_id = release.get("id")
    if not rel_id:
        print(f"[Gitee] Unexpected release response: {release}", file=sys.stderr)
        return 0

    existing_files = list_attachments(args.owner, args.repo, int(rel_id), token)
    upload_url = f"{GITEE_API_BASE}/repos/{args.owner}/{args.repo}/releases/{rel_id}/attach_files"

    for raw_path in args.files:
        p = Path(raw_path)
        if not p.is_file():
            print(f"[Gitee] Skip missing file: {p}")
            continue

        # Remove duplicate attachment of the same filename before re-uploading
        for att in existing_files:
            if str(att.get("name") or "") == p.name and att.get("id"):
                delete_attachment(args.owner, args.repo, int(rel_id), int(att["id"]), token)

        size_mb = p.stat().st_size / (1024 * 1024)
        print(f"[Gitee] Uploading {p.name} ({size_mb:.2f} MB)...")
        try:
            _upload_multipart(upload_url, token, p)
            print(f"[Gitee] Uploaded {p.name} successfully.")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            print(
                f"[Gitee] Warning: upload of {p.name} failed (HTTP {exc.code}): {err_body}\n"
                "[Gitee] Note: Gitee free accounts cap single Release attachments at 100 MB.",
                file=sys.stderr,
            )
        except Exception as exc:
            print(f"[Gitee] Warning: upload of {p.name} failed: {exc}", file=sys.stderr)

    print(f"[Gitee] Sync finished for {args.owner}/{args.repo} {args.tag}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
