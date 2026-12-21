"""Sign content and version transitions independently of the download mirror."""
from __future__ import annotations

import base64
import binascii
from pathlib import Path
import re

PUBLIC_KEY = Path(__file__).resolve().parents[1] / "desktop/src-tauri/update-public-key.txt"
LOCAL_KEY = Path.home() / ".hpm-opt-release/update-ed25519.key"
KEY_ENV = "HPM_UPDATE_SIGNING_KEY"


def _decode(text, size):
    try:
        raw = base64.b64decode(text, validate=True)
    except (ValueError, TypeError, binascii.Error) as exc:
        raise ValueError("Invalid update key or signature encoding") from exc
    if len(raw) != size:
        raise ValueError("Wrong size of key or signature")
    return raw


def message(entry, version):
    source = entry.get("from_version", "")
    kind = "patch" if "from_version" in entry else "full"
    sha = entry.get("sha256", "")
    if not re.fullmatch("[a-f0-9]{64}", sha):
        raise ValueError("Invalid digest")
    for ver in ([version, source] if kind == "patch" else [version]):
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", ver):
            raise ValueError("Expected a stable release version")
    return f"HPM-OPT-Lab-update-v1\n{kind}\n{source}\n{version}\n{sha}\n".encode("ascii")


def verify_entry(entry: dict, version: str) -> None:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    key = Ed25519PublicKey.from_public_bytes(_decode(PUBLIC_KEY.read_text("ascii").strip(), 32))
    try:
        key.verify(_decode(entry.get("signature", ""), 64), message(entry, version))
    except InvalidSignature as exc:
        raise ValueError("Invalid desktop update signature") from exc


def signing_key(value, *, ci):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if not value and not ci and LOCAL_KEY.is_file():
        value = LOCAL_KEY.read_text("ascii").strip()
    if not value:
        raise ValueError(f"Missing {KEY_ENV}. Configure the release secret before signing.")
    private = Ed25519PrivateKey.from_private_bytes(_decode(value.strip(), 32))
    if private.public_key().public_bytes_raw() != _decode(PUBLIC_KEY.read_text("ascii").strip(), 32):
        raise ValueError("The signing key does not match the desktop public key")
    return private


def sign_entry(key, entry, version):
    entry["signature"] = base64.b64encode(key.sign(message(entry, version))).decode("ascii")
    verify_entry(entry, version)
