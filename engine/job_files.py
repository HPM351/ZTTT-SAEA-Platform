"""Keep each job's writable project separate from the selected source file."""
import logging
import os
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from project_config import get_project_copy_dir, get_project_copy_mode, get_task_projects_dir

logger = logging.getLogger(__name__)

PROJECT_ROOT = get_task_projects_dir()
# Windows 上路径超过 260 个字符时要加这个前缀才删得掉
_LONG_PATH = chr(92) * 2 + "?" + chr(92)
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def refresh_project_root() -> Path:
    global PROJECT_ROOT
    PROJECT_ROOT = get_task_projects_dir()
    return PROJECT_ROOT


def copies_enabled() -> bool:
    """设置页“工程副本”选了不复制就是 False：任务直接在源工程上跑。"""
    return get_project_copy_mode() != "none"


def _valid(task_id: str) -> bool:
    return bool(task_id) and Path(task_id).name == task_id and task_id not in {".", ".."}


def copy_location(task_id: str, source_path, default_root: Optional[Path] = None) -> Path:
    """这个任务的副本在哪（只算路径，不看存不存在）。设置页填了副本目录，所有任务都放它的 <任务号> 子目录；
    没填放 default_root（混合 BO 和普通 BO 传自己的归档目录），没给 default_root 的是 PROJECT_ROOT。"""
    root = get_project_copy_dir() or (Path(default_root) if default_root is not None else PROJECT_ROOT)
    return root / task_id / Path(source_path).name


def working_project(task_id: str, source_path, default_root: Optional[Path] = None) -> str:
    """这个任务要打开的 .cst。复制并保留、复制后删除时是副本目录里的那一份（没有就复制一份，续跑沿用）；
    不复制时就是源工程本身。"""
    if not _valid(task_id):
        raise ValueError("无效的任务标识")
    source = Path(source_path).resolve()
    if not copies_enabled():
        return str(source)
    folder = copy_location(task_id, source, default_root).parent
    folder.mkdir(parents=True, exist_ok=True)
    work = folder / source.name
    if work.is_file():
        if source.exists() and work.samefile(source):
            raise ValueError("任务副本与输入工程指向同一文件")
        return str(work)
    with TemporaryDirectory(dir=folder) as staging:
        temporary = Path(staging) / source.name
        shutil.copyfile(source, temporary)
        try:
            # Publish only once. A concurrent opener may already be editing its copy.
            if os.name == "nt":
                temporary.rename(work)
            else:
                os.link(temporary, work)
        except FileExistsError:
            if not work.is_file() or (source.exists() and work.samefile(source)):
                raise
    return str(work)


def _writable_retry(function, path, _error):
    """只读的文件先去掉只读位再删一次。"""
    os.chmod(path, stat.S_IWRITE)
    function(path)


def remove_working_project(task_id: str, source_path, default_root: Optional[Path] = None) -> bool:
    """任务成功结束后删掉它的工程副本（设置页选了“复制，成功后删除”才删）：副本目录里这一个任务的 .cst 和同名
    工程文件夹。归档目录里的其他文件和源工程都不碰。删不掉只记一条日志，不影响任务收尾。"""
    work = None
    try:
        if get_project_copy_mode() != "clean" or not _valid(task_id):
            return False
        source = Path(source_path).resolve()
        work = copy_location(task_id, source, default_root)
        try:
            if work.samefile(source):
                return False
        except OSError:
            pass
        project = work.with_suffix("")
        if project.is_dir() and not os.lstat(project).st_file_attributes & _REPARSE_POINT:
            try:
                shutil.rmtree(project, onerror=_writable_retry)
            except OSError:
                shutil.rmtree(_LONG_PATH + os.path.abspath(project), onerror=_writable_retry)
        work.unlink(missing_ok=True)
    except OSError:
        logger.warning("[%s] 工程副本没删掉，留在 %s", task_id, work, exc_info=True)
        return False
    except Exception as exc:  # noqa: BLE001 红线：删副本只是收拾，不能从任务收尾里抛出去
        logger.warning("[%s] 工程副本没删掉：%s", task_id, exc)
        return False
    # 只放副本的 <任务号> 这一层空了就收掉（BO 在归档目录里的那一层还有正文，收不掉，不用分开写）
    try:
        work.parent.rmdir()
    except OSError:
        pass
    return True
