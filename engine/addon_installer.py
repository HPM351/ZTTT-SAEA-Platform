"""选装组件的安装器：读安装器勾选的结果，第一次启动时把 PyTorch 和本地知识库下载、校验、装到扩展目录。

安装包里不带这两样（12-13 实测：PyTorch 那组下载约 120 MB、装好 550 MB；知识库那组下载约 1.3 GB、装好 1.5 GB）。
安装器的勾选页把结果写在安装目录的
addon_selection.json；程序启动后发现“勾了但没装”，就在第一次启动的页面上问用户要不要现在下载，跳过的以后在设置页装。

pip 的 --target 不看运行环境里已经装了什么（12-13 实测：让它在知识库那组里装，107 个包全装一遍，
torch 还会拉成最新的 2.14.1），所以不让它直接装：先让它在当前运行环境上只算一份清单，下载清单里的轮子并对 sha256，
最后拿本地文件离线装进组件目录。清单里要是出现运行环境里已有的包，说明现有版本不满足要求——组件目录排在
运行环境后面、盖不过它——这时直接报错，不去装。
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import json
import logging
from functools import lru_cache
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from project_config import (
    APP_ROOT,
    get_addons_dir,
    get_app_version,
    mount_addon_paths,
    read_settings,
    write_settings,
)

logger = logging.getLogger(__name__)

ADDON_ORDER = ("pytorch", "embedding")
SITE_PACKAGES = "site-packages"
MARKER_NAME = ".installed.json"
SELECTION_FILE_NAME = "addon_selection.json"
DOWNLOADS_DIR_NAME = "_downloads"
WORK_DIR_NAME = "_work"
# 备用的包索引：默认的源连不上时换它再试一次
PIP_MIRROR_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"

ADDON_SPECS: Dict[str, Dict[str, Any]] = {
    "pytorch": {
        "label": "PyTorch 运行库",
        "description": "神经网络代理模型靠它来算。不装的话代理模型用不了，其余功能不受影响。",
        "size_hint": "下载约 120 MB，装好后约 550 MB",
        "requirements": "requirements-addons-nn.txt",
        "requires": (),
        "probes": ("torch/__init__.py",),
    },
    "embedding": {
        "label": "本地知识库运行库和向量模型",
        "description": "收尾复盘时大模型查本地知识库（设计手册、论文）要用，需要先有 PyTorch。",
        "size_hint": "下载约 1.3 GB，装好后约 1.5 GB",
        "requirements": "requirements-addons-rag.txt",
        "requires": ("pytorch",),
        "probes": ("chromadb/__init__.py", "sentence_transformers/__init__.py"),
    },
}

MODEL_DIR_NAME = "Qwen3-Embedding-0.6B"
# 向量模型是公开的，三个地址下到的是同一份文件；大小和 sha256 取自开发环境里在用的那一份
MODEL_SOURCES: Tuple[str, ...] = (
    f"https://www.modelscope.cn/models/Qwen/{MODEL_DIR_NAME}/resolve/master",
    f"https://hf-mirror.com/Qwen/{MODEL_DIR_NAME}/resolve/main",
    f"https://huggingface.co/Qwen/{MODEL_DIR_NAME}/resolve/main",
)
EMBEDDING_MODEL_FILES: Dict[str, Tuple[int, str]] = {
    "1_Pooling/config.json": (313, "37bf193fa101f19101bfad9c31d3eb0f786e247b7b1e5cb7f007d730eed1ddbd"),
    "config.json": (727, "b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9"),
    "config_sentence_transformers.json": (215, "10667c72ddb772627bf1780cb7f86af8e2ae0032b8c243c731172064105c6961"),
    "generation_config.json": (117, "28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb"),
    "merges.txt": (1671853, "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5"),
    "model.safetensors": (1191586416, "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd"),
    "modules.json": (349, "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf"),
    "tokenizer.json": (11423705, "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a"),
    "tokenizer_config.json": (9706, "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0"),
    "vocab.json": (2776833, "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"),
}


class AddonError(Exception):
    """装不上时给用户看的原因。"""


class AddonCancelled(Exception):
    """用户点了取消。"""


# 下载中途断了（超时、连接被重置、读到一半断开）属于这几种；这类错重试有用，别的不重试
RETRYABLE = (AddonError, OSError, ValueError, HTTPException)
# 一个文件最多试几次、向量模型的地址轮流试几轮；重试前等多久（第几次重试取第几个，超出取最后一个）
DOWNLOAD_ATTEMPTS = 3
MODEL_ROUNDS = 2
RETRY_WAITS = (0, 3, 8)


# ==========================================
# 安装器留下的勾选结果
# ==========================================

def get_selection_path() -> Path:
    custom = os.getenv("HPM_ADDON_SELECTION_FILE", "").strip()
    if custom:
        return Path(custom).expanduser()
    # 装好的程序在 <安装目录>\app 里跑，勾选结果在它的上一级
    return APP_ROOT.parent / SELECTION_FILE_NAME


def read_selection() -> Optional[Dict[str, Any]]:
    """安装器勾选页留下的结果。没有这个文件、读不出来或者一个都没勾，都返回 None。"""
    path = get_selection_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    selected = [name for name in ADDON_ORDER if raw.get(name) is True]
    if not selected:
        return None
    # 知识库那组离不开 PyTorch，只勾了它就按两个都勾了处理
    if "embedding" in selected and "pytorch" not in selected:
        selected.insert(0, "pytorch")
    return {"selected": selected, "version": str(raw.get("version") or ""), "path": str(path)}


def normalize_requested(names: Sequence[str]) -> List[str]:
    """要装的组件按先后顺序排好，认不得的名字丢掉；要用的前提组件不在里面就补上。"""
    wanted = [name for name in ADDON_ORDER if name in set(names)]
    for name in list(wanted):
        for dependency in ADDON_SPECS[name]["requires"]:
            if dependency not in wanted:
                wanted.insert(wanted.index(name), dependency)
    return wanted


def _selection_key(selected: Sequence[str]) -> str:
    return ",".join(selected)


def is_dismissed(name: str, selection: Optional[Dict[str, Any]]) -> bool:
    """用户对“这一份勾选结果”说过暂不安装。安装器下次写出不一样的勾选，会再问一次。"""
    if not selection:
        return False
    dismissed = read_settings().get("addons_dismissed") or {}
    return dismissed.get(name) == _selection_key(selection["selected"])


def dismiss(names: Sequence[str], selection: Optional[Dict[str, Any]]) -> None:
    current = dict(read_settings().get("addons_dismissed") or {})
    for name in names:
        if name in ADDON_SPECS:
            current[name] = _selection_key(selection["selected"]) if selection else ""
    write_settings({"addons_dismissed": current})


def addon_dir(addons_dir, name: str) -> Path:
    return Path(addons_dir) / name


@lru_cache(maxsize=96)
def _model_hash(path, stamp):
    # 大权重只在文件身份、大小或时间戳变化时重读，防止安装页每轮询一次读 1.2 GB。
    return _sha256_of(path)


def damaged_model_files(model, *, verify=False):
    bad = []
    for rel, (size, wanted) in EMBEDDING_MODEL_FILES.items():
        path = Path(model) / rel
        try:
            info = path.stat()
            stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if info.st_size != size or (_sha256_of(path) if verify else _model_hash(path, stamp)) != wanted:
                bad.append(rel)
        except OSError:
            bad.append(rel)
    return bad


def _runtime_files(site, name):
    return all((site / probe).is_file() for probe in ADDON_SPECS[name]["probes"])


def is_installed(addons_dir, name: str) -> bool:
    base = addon_dir(addons_dir, name)
    if name not in ADDON_SPECS or not (base / MARKER_NAME).is_file():
        return False
    if not _runtime_files(base / SITE_PACKAGES, name):
        return False
    return name != "embedding" or not damaged_model_files(base / MODEL_DIR_NAME)


def _available(addons_dir, name):
    if is_installed(addons_dir, name):
        return True
    if not usable_in_environment(name):
        return False
    if name == "embedding":
        from project_config import get_rag_model_dir
        return not damaged_model_files(get_rag_model_dir())
    return True


def usable_in_environment(name: str) -> bool:
    """不看扩展目录，当前这个 Python 环境里能不能直接用（开发环境里 torch 来自 venv 就是这种）。只找位置，不导入。"""
    if name == "pytorch":
        return importlib.util.find_spec("torch") is not None
    if name == "embedding":
        return all(importlib.util.find_spec(module) is not None
                   for module in ("torch", "sentence_transformers", "chromadb"))
    return False


def pending_addons(addons_dir, selection: Optional[Dict[str, Any]] = None) -> List[str]:
    """安装时勾了、还没装、也没说过暂不装的组件。第一次启动的下载页照着它决定开不开。"""
    selection = selection if selection is not None else read_selection()
    if not selection:
        return []
    return [name for name in selection["selected"]
            if not _available(addons_dir, name)
            and not is_dismissed(name, selection)]


def addon_status() -> Dict[str, Any]:
    """下载页要的全部状态。不导入 torch，页面轮询和每次启动时查都不贵。"""
    from project_config import get_rag_kb_dir

    addons_dir = get_addons_dir()
    selection = read_selection()
    items: Dict[str, Dict[str, Any]] = {}
    for name in ADDON_ORDER:
        spec = ADDON_SPECS[name]
        installed = is_installed(addons_dir, name)
        item = {
            "label": spec["label"],
            "description": spec["description"],
            "size_hint": spec["size_hint"],
            "requires": list(spec["requires"]),
            "selected": bool(selection and name in selection["selected"]),
            "installed": installed,
            # 扩展目录里没有，但当前环境里本来就有（开发环境），也不用再装
            "available": _available(addons_dir, name),
            "dismissed": is_dismissed(name, selection),
        }
        if name == "embedding":
            # 知识库内容（向量库 kb_data）不在下载范围里：安装包带了一份（app\knowledge\kb_data），找不到时提示自己放
            kb_dir = get_rag_kb_dir()
            item["kb_dir"] = str(kb_dir)
            item["kb_ready"] = (Path(kb_dir) / "chroma.sqlite3").is_file()
            item["packages_ready"] = _runtime_files(addon_dir(addons_dir, name) / SITE_PACKAGES, name) or usable_in_environment(name)
            item["model_issues"] = damaged_model_files(addon_dir(addons_dir, name) / MODEL_DIR_NAME)
            item["model_ready"] = not item["model_issues"]
        items[name] = item
    return {
        "addons_dir": str(addons_dir),
        "selection": selection,
        "items": items,
        "pending": pending_addons(addons_dir, selection),
    }


# ==========================================
# 清单、下载、安装这几步
# ==========================================

def _canonical(name: Any) -> str:
    return re.sub(r"[-_.]+", "-", str(name or "")).strip("-").lower()


def _visible_distributions(extra_paths: Sequence = ()) -> Dict[str, Tuple[str, str]]:
    """运行环境和已装组件的 site-packages 里各有哪些包：{规范化的名字: (版本, 所在目录)}。"""
    paths = sysconfig.get_paths()
    roots: List[str] = [paths.get("purelib", ""), paths.get("platlib", "")] + [str(p) for p in extra_paths]
    found: Dict[str, Tuple[str, str]] = {}
    for root in roots:
        if not root or not Path(root).is_dir():
            continue
        for dist in importlib.metadata.distributions(path=[root]):
            name = dist.metadata.get("Name") if dist.metadata else None
            if name:
                found.setdefault(_canonical(name), (dist.version, root))
    return found


def _required_by(items: Sequence[Dict[str, Any]], name: str) -> List[str]:
    """清单里谁要这个包、要什么版本，报错时说清楚用。"""
    hits: List[str] = []
    for item in items:
        meta = item.get("metadata") or {}
        for raw in meta.get("requires_dist") or []:
            head = str(raw).split(";", 1)[0].strip()
            wanted = _canonical(re.split(r"[\s(\[<>=!~;]", head, 1)[0])
            if wanted == name:
                hits.append(f"{head}（{meta.get('name', '?')} 要用）")
    return hits


def split_plan(items: Sequence[Dict[str, Any]], visible: Dict[str, Tuple[str, str]]):
    """把清单分成“要下载的”和“运行环境里已有的”。已有的包版本不一样，说明现有版本不满足要求。"""
    to_install: List[Dict[str, Any]] = []
    kept: List[Dict[str, Any]] = []
    for item in items:
        meta = item.get("metadata") or {}
        name = _canonical(meta.get("name"))
        version = str(meta.get("version") or "")
        have = visible.get(name)
        if have is None:
            to_install.append(item)
        elif have[0] == version:
            kept.append(item)
        else:
            wanted = "；".join(_required_by(items, name)) or "依赖要求"
            raise AddonError(
                f"运行环境里已经有 {name} {have[0]}，组件要的是 {version}（{wanted}）。"
                "组件目录排在运行环境后面、盖不过它，这个组件现在装不了。"
            )
    return to_install, kept


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _total_length(headers, resumed: bool) -> int:
    if resumed:
        match = re.search(r"/(\d+)\s*$", headers.get("Content-Range", ""))
        return int(match.group(1)) if match else 0
    length = headers.get("Content-Length", "")
    return int(length) if length.isdigit() else 0


def download_file(
    url: str,
    dest,
    *,
    expected_sha256: str = "",
    expected_size: int = 0,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel: Optional[threading.Event] = None,
    timeout: float = 30.0,
    chunk_size: int = 1 << 18,
) -> int:
    """把 url 下到 dest。没下完的那份是 dest.part，重试时接着下（对方不支持续传就从头下）。
    下完对大小和 sha256，sha256 不对就删掉这份坏文件并报错。返回这一次实际下到的字节数。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    expected = expected_sha256.strip().lower()
    if dest.is_file():
        # 上一次已经下好的：对得上就直接用，对不上重下
        if (not expected_size or dest.stat().st_size == expected_size) and (not expected or _sha256_of(dest) == expected):
            return 0
        dest.unlink()

    part = dest.with_name(dest.name + ".part")
    done = part.stat().st_size if part.is_file() else 0
    if expected_size and done > expected_size:
        part.unlink()
        done = 0
    headers = {"User-Agent": f"HPM-OPT-Lab/{get_app_version()}", "Accept-Encoding": "identity"}
    if done:
        headers["Range"] = f"bytes={done}-"
    fetched = 0
    complete = bool(expected_size) and done == expected_size
    if not complete:
        # 上次下完了、还没来得及校验就被打断的那一份，这里接着校验，不重下
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                status = getattr(resp, "status", resp.getcode())
                resumed = bool(done) and status == 206
                if not resumed:
                    done = 0
                total = expected_size or _total_length(resp.headers, resumed)
                with part.open("ab" if resumed else "wb") as fh:
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise AddonCancelled()
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        fh.write(chunk)
                        fetched += len(chunk)
                        done += len(chunk)
                        if progress is not None:
                            progress(done, total)
        except urllib.error.HTTPError as exc:
            # 416：已有的那一段已经是整个文件
            if exc.code != 416 or not done:
                raise
    if expected_size and done != expected_size:
        raise AddonError(f"文件大小不对：应有 {expected_size} 字节，实际 {done} 字节。")
    digest = _sha256_of(part)
    if expected and digest != expected:
        part.unlink(missing_ok=True)
        raise AddonError(f"SHA256 校验没通过（应有 {expected[:12]}…，实际 {digest[:12]}…），这份坏文件已删掉。")
    part.replace(dest)
    return fetched


def _filename_of(url: str) -> str:
    name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    if not name or name in {".", ".."} or any(ch in name for ch in "/\\:"):
        raise AddonError(f"下载地址里认不出文件名：{url}")
    return name


# 让 pip 在算清单时把已装组件的 site-packages 也算进“当前环境”：嵌入式 Python 不认 PYTHONPATH，只能这样带进去
_PIP_LAUNCHER = (
    "import os, runpy, sys\n"
    "for extra in sys.argv[1].split(os.pathsep):\n"
    "    if extra:\n"
    "        sys.path.append(extra)\n"
    "sys.argv = ['pip'] + sys.argv[2:]\n"
    "runpy.run_module('pip', run_name='__main__')\n"
)


def _terminate_when(proc: subprocess.Popen, cancel: threading.Event, finished: threading.Event) -> None:
    while not finished.wait(0.2):
        if cancel.is_set():
            if proc.poll() is None:
                proc.terminate()
            return


def _run_pip(args: Sequence[str], cancel: threading.Event, log: List[str], extra_path: Sequence = ()) -> int:
    """用当前解释器跑一次 pip，输出只留最后几行备查。点了取消就把它结束掉。"""
    if extra_path:
        command = [sys.executable, "-c", _PIP_LAUNCHER, os.pathsep.join(str(p) for p in extra_path), *args]
    else:
        command = [sys.executable, "-m", "pip", *args]
    command += ["--disable-pip-version-check", "--no-input", "--no-cache-dir"]
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen(  # noqa: S603 命令是这里拼的，参数里没有用户输入
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    finished = threading.Event()
    threading.Thread(target=_terminate_when, args=(proc, cancel, finished), daemon=True).start()
    try:
        assert proc.stdout is not None
        with proc.stdout:
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    log.append(line)
                    del log[:-40]
    finally:
        finished.set()
    code = proc.wait()
    if cancel.is_set():
        raise AddonCancelled()
    return code


def resolve_plan(
    requirements, work, cancel: threading.Event, log: List[str], index_url: str = "", extra_path: Sequence = (),
) -> List[Dict[str, Any]]:
    """让 pip 只算不装（--dry-run --report），得到在当前环境上还缺哪些包、从哪下、sha256 是多少。"""
    requirements, work = Path(requirements), Path(work)
    work.mkdir(parents=True, exist_ok=True)
    report = work / "pip-report.json"
    report.unlink(missing_ok=True)
    args = ["install", "--dry-run", "--quiet", "--report", str(report),
            "--retries", "2", "--timeout", "20", "-r", str(requirements)]
    if index_url:
        args += ["--index-url", index_url]
    code = _run_pip(args, cancel, log, extra_path)
    if code != 0:
        raise AddonError(f"pip 退出码 {code}；最后一行输出：{log[-1] if log else '无'}")
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AddonError("pip 没有给出依赖清单") from exc
    return [item for item in (data.get("install") or [])
            if isinstance(item, dict) and isinstance(item.get("metadata"), dict) and isinstance(item.get("download_info"), dict)]


def install_wheels(wheel_dir, site, items: Sequence[Dict[str, Any]], cancel: threading.Event, log: List[str]) -> None:
    """拿下载好的轮子离线装进 site（只装清单里的，不再让 pip 解析依赖）。"""
    args = ["install", "--no-index", "--no-deps", "--no-warn-script-location",
            "--find-links", str(wheel_dir), "--target", str(site)]
    args += [f"{item['metadata']['name']}=={item['metadata']['version']}" for item in items]
    code = _run_pip(args, cancel, log)
    if code != 0:
        raise AddonError("把下载好的包装进组件目录失败；pip 最后几行输出：\n" + "\n".join(log[-6:]))


def _initial_state() -> Dict[str, Any]:
    return {
        "running": False,
        "stage": "idle",
        "addon": "",
        "detail": "",
        "source": "",
        "item_index": 0,
        "item_count": 0,
        "item_done": 0,
        "item_total": 0,
        "requested": [],
        "finished": [],
        "message": "",
        "error": "",
        "started_at": 0.0,
        "updated_at": 0.0,
        "log": [],
    }


# ==========================================
# 一次安装
# ==========================================

class AddonInstaller:
    """同一时间只装一组；状态留给页面轮询。"""

    def __init__(self, *, addons_dir: Callable[[], Path] = get_addons_dir, requirements_dir=None,
                 clock: Callable[[], float] = time.time):
        self._addons_dir = addons_dir
        self._requirements_dir = Path(requirements_dir) if requirements_dir else APP_ROOT
        self._clock = clock
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._state = _initial_state()
        self._thread: Optional[threading.Thread] = None

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {**self._state, "requested": list(self._state["requested"]),
                    "finished": list(self._state["finished"]), "log": list(self._state["log"])}

    def _update(self, **fields: Any) -> None:
        with self._lock:
            self._state.update(fields, updated_at=self._clock())

    def _finish(self, stage: str, message: str = "", error: str = "") -> None:
        self._update(running=False, stage=stage, message=message, error=error)

    def start(self, names: Sequence[str], wait: bool = False) -> Dict[str, Any]:
        """开始装。已经在装就抛 RuntimeError（页面提示等它装完）。wait=True 在当前线程里装完再返回。"""
        wanted = normalize_requested(names)
        if not wanted:
            raise ValueError("没有说要装哪个组件")
        with self._lock:
            if self._state["running"]:
                raise RuntimeError("already installing")
            self._cancel = threading.Event()
            now = self._clock()
            self._state = {
                **_initial_state(), "running": True, "requested": wanted,
                "message": "准备安装", "started_at": now, "updated_at": now,
            }
        if wait:
            self._worker(wanted)
        else:
            self._thread = threading.Thread(target=self._worker, args=(wanted,), name="addon-installer", daemon=True)
            self._thread.start()
        return self.snapshot()

    def cancel(self) -> None:
        self._cancel.set()

    def _worker(self, wanted: Sequence[str]) -> None:
        try:
            self.run(wanted)
        except AddonCancelled:
            self._finish("cancelled", message="已取消。下了一半的文件留着，下次从断开的地方接着下。")
        except AddonError as exc:
            self._finish("error", error=str(exc))
        except Exception as exc:  # noqa: BLE001 装不上要给页面留下一句原因，不能让线程悄悄死掉
            logger.exception("选装组件安装出错")
            self._finish("error", error=f"安装出错：{exc}")

    def run(self, wanted: Sequence[str]) -> None:
        addons_dir = Path(self._addons_dir())
        downloads = addons_dir / DOWNLOADS_DIR_NAME
        work = addons_dir / WORK_DIR_NAME
        for name in wanted:
            label = ADDON_SPECS[name]["label"]
            if is_installed(addons_dir, name) or (name == "pytorch" and "embedding" in wanted and usable_in_environment(name)):
                self._update(addon=name, stage="done", message=f"{label}已经装过")
                self._finish_one(name)
                continue
            self._update(addon=name)
            work.mkdir(parents=True, exist_ok=True)
            base = addon_dir(addons_dir, name)
            if name == "embedding" and (_runtime_files(base / SITE_PACKAGES, name) or usable_in_environment(name)):
                # 环境已有依赖时也可以独立修复缺失或损坏的模型文件。
                model = base / MODEL_DIR_NAME
                damaged = damaged_model_files(model, verify=True)
                self._update(stage="downloading", item_count=len(damaged), message="正在验证和修复向量模型")
                for index, rel in enumerate(damaged):
                    self._update(detail=rel, item_index=index, item_done=0, item_total=0)
                    self._download_model_file(rel, model / rel, *EMBEDDING_MODEL_FILES[rel])
                self._publish_marker(base, name)
            else:
                self._install_one(name, addons_dir, downloads, work)
            self._finish_one(name)
        if all(is_installed(addons_dir, name) for name in ADDON_ORDER):
            # 两组都有了，留着接着断点往下下用的东西就用不上了
            shutil.rmtree(downloads, ignore_errors=True)
        self._finish("done", message="选装组件已装好")

    def _finish_one(self, name: str) -> None:
        with self._lock:
            finished = list(self._state["finished"])
            if name not in finished:
                finished.append(name)
            self._state.update(finished=finished, updated_at=self._clock())

    def _progress(self, done: int, total: int) -> None:
        self._update(item_done=done, item_total=total)

    def _try_times(self, what: str, attempts: int, action: Callable[[int], Any], note: str = "断了，正在重试") -> Any:
        """网络时好时坏：没下下来的多试几次，每次都接着断点往下下。点取消随时停。"""
        last: BaseException = AddonError("没有开始下载")
        for attempt in range(attempts):
            if attempt:
                self._update(message=f"{what}{note}")
                if self._cancel.wait(RETRY_WAITS[min(attempt, len(RETRY_WAITS) - 1)]):
                    raise AddonCancelled()
            try:
                return action(attempt)
            except AddonCancelled:
                raise
            except RETRYABLE as exc:
                last = exc
                logger.warning("%s 第 %d 次没下下来：%s", what, attempt + 1, exc)
        raise AddonError(f"{what} 没下下来（试了 {attempts} 次）：{last}")

    def _install_one(self, name: str, addons_dir: Path, downloads: Path, work: Path) -> None:
        spec = ADDON_SPECS[name]
        label = spec["label"]
        base = addon_dir(addons_dir, name)
        site = base / SITE_PACKAGES
        # 已经装好的别的组件算进当前环境（知识库那组要用 PyTorch 组件里的 torch，不重复装）
        extra = [addon_dir(addons_dir, other) / SITE_PACKAGES
                 for other in ADDON_ORDER if other != name and is_installed(addons_dir, other)]

        self._update(stage="resolving", detail="", source="", item_index=0, item_count=0,
                     item_done=0, item_total=0, message=f"正在查 {label} 需要哪些包")
        requirements = self._requirements_dir / spec["requirements"]
        if not requirements.is_file():
            raise AddonError(f"找不到依赖清单 {requirements}")
        items: Optional[List[Dict[str, Any]]] = None
        failures: List[str] = []
        for index_url in ("", PIP_MIRROR_INDEX):
            log: List[str] = []
            try:
                items = resolve_plan(requirements, work, self._cancel, log, index_url, extra)
                if index_url:
                    self._update(source="国内镜像")
                break
            except AddonError as exc:
                failures.append(f"{'国内镜像' if index_url else '默认的源'}：{exc}")
        if items is None:
            raise AddonError("查不到要装哪些包（需要联网）：\n" + "\n".join(failures))

        to_install, kept = split_plan(items, _visible_distributions(extra))
        model_files = damaged_model_files(base / MODEL_DIR_NAME, verify=True) if name == "embedding" else []
        if not to_install and not model_files:
            raise AddonError(f"当前运行环境里已经有 {label} 要的 {len(kept)} 个包，不需要另装。")

        self._update(stage="downloading", message=f"正在下载 {label}", item_count=len(to_install) + len(model_files))
        for offset, item in enumerate(to_install):
            meta = item["metadata"]
            info = item["download_info"]
            url = str(info.get("url") or "")
            expected = str(((info.get("archive_info") or {}).get("hashes") or {}).get("sha256") or "")
            local = downloads / _filename_of(url)
            what = f"{meta.get('name')} {meta.get('version')}"
            self._update(detail=what, item_index=offset, item_done=0, item_total=0, message=f"正在下载 {label}")
            self._try_times(what, DOWNLOAD_ATTEMPTS,
                            lambda _attempt: download_file(url, local, expected_sha256=expected,
                                                           progress=self._progress, cancel=self._cancel))
            item["local"] = str(local)
        for offset, rel in enumerate(model_files, start=len(to_install)):
            size, digest = EMBEDDING_MODEL_FILES[rel]
            self._update(detail=rel, item_index=offset, item_done=0, item_total=0, message=f"正在下载 {label}")
            self._download_model_file(rel, base / MODEL_DIR_NAME / rel, size, digest)

        self._update(stage="installing", detail="", item_done=0, item_total=0, message=f"正在把 {label} 装进组件目录")
        if to_install:
            log: List[str] = []  # 装失败时把 pip 最后几行给用户看
            staged = base / f"{SITE_PACKAGES}.new"
            old = base / f"{SITE_PACKAGES}.old"
            shutil.rmtree(staged, ignore_errors=True)
            install_wheels(downloads, staged, to_install, self._cancel, log)
            if self._cancel.is_set():
                raise AddonCancelled()
            base.mkdir(parents=True, exist_ok=True)
            if old.is_dir() and not site.exists():
                old.replace(site)
            if old.exists():
                # 旧版本留下的备份未经核对，绝不在重试时直接删除。
                old.replace(old.with_name(f"{old.name}.saved-{time.time_ns()}"))
            if site.is_dir():
                site.replace(old)
            try:
                staged.replace(site)
                self._publish_marker(base, name)
            except BaseException:
                if site.is_dir():
                    site.replace(staged)
                if old.is_dir():
                    old.replace(site)
                raise
            shutil.rmtree(old, ignore_errors=True)
        else:
            self._publish_marker(base, name)
        mount_addon_paths()

        for item in to_install:
            try:
                Path(item.get("local", "")).unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)

    def _publish_marker(self, base, name):
        if self._cancel.is_set():
            raise AddonCancelled()
        if not _runtime_files(base / SITE_PACKAGES, name) and not usable_in_environment(name):
            raise AddonError("组件缺少关键运行库文件，请重试")
        if name == "embedding":
            damaged = damaged_model_files(base / MODEL_DIR_NAME, verify=True)
            if damaged:
                raise AddonError("模型复核未通过，请重试。异常文件 " + "、".join(damaged))
        marker = {"addon": name, "app_version": get_app_version(), "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        base.mkdir(parents=True, exist_ok=True)
        temp = base / (MARKER_NAME + ".tmp")
        temp.write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(base / MARKER_NAME)
        _model_hash.cache_clear()

    def _download_model_file(self, rel: str, dest: Path, size: int, digest: str) -> None:
        def fetch(attempt: int) -> None:
            # 三个地址下到的是同一份文件，轮流试；一轮都不行再来一轮
            index = attempt % len(MODEL_SOURCES)
            if index:
                self._update(source=f"备用地址 {index}")
            download_file(f"{MODEL_SOURCES[index]}/{rel}", dest, expected_sha256=digest, expected_size=size,
                          progress=self._progress, cancel=self._cancel)

        self._try_times(f"向量模型 {rel}", MODEL_ROUNDS * len(MODEL_SOURCES), fetch, note="还没下下来，换个地址再试")


_INSTALLER: Optional[AddonInstaller] = None
_INSTALLER_LOCK = threading.Lock()


def get_installer() -> AddonInstaller:
    global _INSTALLER
    with _INSTALLER_LOCK:
        if _INSTALLER is None:
            _INSTALLER = AddonInstaller()
        return _INSTALLER
