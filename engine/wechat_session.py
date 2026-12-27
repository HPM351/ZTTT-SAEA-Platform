"""Version-independent, user-scoped Windows storage for the ClawBot binding.

Keep the token out of settings, database backups, project exports and support bundles.
"""
from __future__ import annotations

from ctypes import Structure, byref, c_void_p, c_uint32, create_string_buffer, string_at
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import tempfile

from engine.wechat_ilink import Account, Problem


class _Blob(Structure):
    _fields_ = [("length", c_uint32), ("data", c_void_p)]


def _dpapi(data: bytes, *, decrypt=False) -> bytes:
    import ctypes

    # Use user-scoped DPAPI with UI disabled. Never retry with plaintext storage.
    source = create_string_buffer(data)
    raw = _Blob(len(data), ctypes.addressof(source))
    result = _Blob()
    dll = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = dll.CryptUnprotectData if decrypt else dll.CryptProtectData
    fn.argtypes = [ctypes.POINTER(_Blob), c_void_p, c_void_p, c_void_p,
                   c_void_p, c_uint32, ctypes.POINTER(_Blob)]
    fn.restype = ctypes.c_int
    if not fn(byref(raw), None, None, None, None, 1, byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return string_at(result.data, result.length)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [c_void_p]
        free.restype = c_void_p
        free(result.data)


def session_path() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if os.name != "nt" or not local or not Path(local).is_absolute():
        return None
    return Path(local) / "HPM-OPT-Lab-WeChat" / "binding-v2.dpapi"


def legacy_path(folder: Path) -> Path:
    """The only previous binding eligible for import is the current database's."""
    import database
    current = os.path.normcase(os.path.abspath(database.DB_PATH))
    scope = hashlib.sha256(current.encode("utf-8")).hexdigest()[:32]
    return folder / (scope + ".dpapi")


class SessionStore:
    def __init__(self, path: Path | None):
        self.path = path

    @property
    def available(self):
        return self.path is not None

    def exists(self):
        return self.available and self.path.is_file()

    def adopt_previous(self):
        """Upgrade only a readable, matching v1 record. Never pick another user's old database."""
        if not self.available or self.exists() or self.path.name != "binding-v2.dpapi":
            return
        folder = self.path.parent
        if not folder.is_dir() or (folder / "binding-v2.disabled").exists():
            return
        old = legacy_path(folder)
        if old.is_file():
            # The file format and DPAPI user scope are unchanged. Atomic rename, no plaintext.
            previous = SessionStore(old)
            previous.load()
            try:
                old.rename(self.path)
            except OSError:
                if not self.exists():
                    raise Problem("升级微信绑定时无法保存。原绑定已保留，请检查用户目录权限后重试。") from None

    def load(self) -> tuple[Account, bool]:
        try:
            if self.path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError
            raw = self.path.read_bytes()
            if not raw:
                raise ValueError
            data = json.loads(_dpapi(raw, decrypt=True))
            account = Account(**data["account"])
            if (not isinstance(account.cursor, str) or not isinstance(account.seen, list)
                    or len(account.seen) > 128 or not all(isinstance(s, str) for s in account.seen)):
                raise ValueError
            return account, data["auto_start"] is True
        except (OSError, ValueError, KeyError, TypeError, AttributeError, Problem):
            raise Problem("此 Windows 用户无法恢复微信会话，请清除本地会话后重新绑定。") from None

    def save(self, account: Account, auto_start: bool):
        if not self.available:
            raise Problem("此环境无法加密保存会话，请选择仅本次连接。")
        tmp = None
        try:
            raw = json.dumps({"account": asdict(account), "auto_start": auto_start},
                             ensure_ascii=False).encode("utf-8")
            encrypted = _dpapi(raw)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                tmp = Path(f.name)
                f.write(encrypted)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError:
            raise Problem("无法保存加密会话，请检查本机用户目录的可写权限。") from None
        finally:
            if tmp:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def forget(self):
        if self.available:
            try:
                if self.path.name == "binding-v2.dpapi" and self.path.parent.is_dir():
                    # Clearing the new binding must not resurrect an older one on a different workspace.
                    (self.path.parent / "binding-v2.disabled").touch()
                self.path.unlink(missing_ok=True)
            except OSError:
                raise Problem("无法删除本地微信会话，请检查文件权限。") from None
