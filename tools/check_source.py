"""Inspect the actual Git blobs selected for a commit or a desktop build, never the user's live DB."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]
SEED = "knowledge/lawlib.seed.db"
KB = "knowledge/kb_data/chroma.sqlite3"
INDEX = {"data_level0.bin", "header.bin", "length.bin", "link_lists.bin", "index_metadata.pickle"}
LOCAL = re.compile(
    r"(?:^|/)(?:\.ordewell|\.venv|node_modules|reports|experiments|error_packages|backups|"
    r"HPM_Data|assistant_docs|logs|magic_runs|task_projects|release_out|bo_drafts|agent-kit|__pycache__)/"
    r"|^(?:docs/bo_replay/|docs/cst_to_magic3d_handoff\.md$|configs/.*\.json$|desktop/src-tauri/(?:target|staging|gen)/)"
    r"|(?:^|/)(?:\.env(?!\.example$)(?:\..*)?|bootstrap\.json|app_settings\.json|window_state\.json|"
    r"observe_table\.txt|id_(?:rsa|ed25519|ecdsa)|\.npmrc|\.pypirc)$"
    r"|\.(?:cst|m3d|grd|fld|par|rex|vu3|sum|toc|bix|db(?:[.-].*)?|sqlite3?(?:[.-].*)?|log|"
    r"pem|pfx|p12|priv|key|kdbx|pyc|exe|dll|zip|7z|rar|bak|lnk)$", re.I)
# Match credentials and account-specific identifiers without printing or retaining matches.
MARKERS = (
    ("API credential", re.compile(rb"(?<![\w-])(?:sk-[\w-]{25,}|gh[pousr]_[A-Za-z0-9]{25,}|"
                                  rb"github_pat_[\w]{25,}|AKIA[A-Z0-9]{16}|glpat-[\w-]{20,})")),
    ("private key", re.compile(rb"-----BEGIN [A-Z0-9 -]{0,25}PRIVATE KEY-----")),
    ("login token", re.compile(rb"eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{12,}")),
    ("hardcoded signing secret", re.compile(rb"(?im)^\s*(?:JWT_)?SECRET_KEY\s*=\s*['\"][^'\"]{12,}['\"]")),
    ("credential in URL", re.compile(rb"(?i)https?://[^ /:\r\n]{1,80}:[^ /\r\n@]{3,120}@[\w.-]+")),
    ("account path", re.compile(rb"(?i)wxid_[a-z0-9_]{7,}|[a-z]:[\\/]+users[\\/]+[a-z0-9_.-]{2,}")),
    ("task identifier", re.compile(rb"(?i)\b(?:sim_[a-f0-9]{10,}|cst_[a-f0-9]{12,}|magic_[a-f0-9]{14,})\b")),
)
RUNTIME_DIRS = ("engine/", "hpm-frontend/src/", "hpm-frontend/public/", "desktop/src-tauri/src/",
                "tools/bo_mcp/", "knowledge/", "models/")


def git(root, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(root), *args], stderr=subprocess.PIPE)


def files(root, staged):
    cmd = ("ls-files", "-z", "--stage") if staged else ("ls-tree", "-rz", "HEAD")
    entries = {}
    for row in git(root, *cmd).split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        mode, middle, last = meta.split()
        path = name.decode("utf-8")
        if (mode not in (b"100644", b"100755") or path in entries
                or (staged and last != b"0") or (not staged and middle != b"blob")):
            raise ValueError("Unmerged, linked or non-regular entry in release source")
        entries[path] = middle if staged else last
    if not entries:
        raise ValueError("Empty source tree")
    return entries


def markers(content):
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        content = content.decode("utf-16", errors="replace").encode("utf-8")
    return [label for label, pattern in MARKERS if pattern.search(content)]


def check_indexes(entries, read):
    indexes = {name for name in entries if name.startswith("knowledge/kb_data/")}
    if not indexes:
        return []
    if KB not in entries:
        return ["knowledge/kb_data: missing database snapshot"]
    # Read the ID from a disposable copy of the Git blob. Do not open the working knowledge base.
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp).resolve() / "kb.sqlite3"
        db.write_bytes(read(entries[KB]))
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            segments = conn.execute("SELECT id FROM segments WHERE scope='VECTOR'").fetchall()
        if len(segments) != 1:
            return ["knowledge/kb_data: expected one active vector index"]
        segment = UUID(segments[0][0])
    expected = {KB} | {f"knowledge/kb_data/{segment}/{name}" for name in INDEX}
    return [f"{name}: missing or inactive knowledge asset" for name in sorted(indexes ^ expected)]


def inspect(root, *, staged=False, release=False):
    entries = files(root, staged)
    problems = []
    if release:
        # The packager reads code from disk but retrieves built-in data from HEAD.
        if (git(root, "diff", "--no-ext-diff", "--no-textconv", "--name-only", "-z", "HEAD")
                or git(root, "diff", "--cached", "--name-only", "-z", "HEAD")):
            problems.append("Commit the reviewed sources before building a release")
        for name in git(root, "ls-files", "-z", "--others", "--exclude-standard").decode().split("\0"):
            if name.startswith(RUNTIME_DIRS) or ("/" not in name and name.endswith(".py")):
                problems.append("Untracked runtime source with sensitive path" if markers(name.encode()) else f"{name}: untracked runtime source")
    with subprocess.Popen(["git", "-C", str(root), "cat-file", "--batch"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        def read(oid):
            proc.stdin.write(oid + b"\n")
            proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[:2] != [oid, b"blob"]:
                raise ValueError("Missing Git object")
            data = proc.stdout.read(int(header[2]))
            if len(data) != int(header[2]) or proc.stdout.read(1) != b"\n":
                raise ValueError("Truncated Git object")
            return data

        try:
            problems.extend(check_indexes(entries, read))
            for name, oid in entries.items():
                if markers(name.encode()):
                    problems.append("Sensitive information in a file name (path withheld)")
                    continue
                if name not in {SEED, KB} and LOCAL.search(name):
                    problems.append(f"{name}: local file or generated output")
                    continue
                if name.startswith("knowledge/kb_data/"):
                    continue
                labels = markers(read(oid))
                if labels:
                    problems.append(f"{name}: {', '.join(sorted(set(labels)))}")
        finally:
            proc.stdin.close()
    if proc.returncode:
        raise ValueError("Git object read failed")
    return len(entries), problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="inspect the complete proposed index")
    mode.add_argument("--release", action="store_true", help="require a clean release checkout")
    args = parser.parse_args()
    try:
        count, problems = inspect(ROOT, staged=args.staged, release=args.release)
    except (OSError, ValueError, subprocess.CalledProcessError, sqlite3.Error) as error:
        print(f"Source inspection failed ({type(error).__name__})", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"Checked {count} Git files, {len(problems)} findings")
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
