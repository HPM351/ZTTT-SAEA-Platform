"""Keep each job's writable project separate from the selected source file."""
import hashlib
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


def _file_revision(path):
    # Windows 的创建时间、大小、mtime 和文件号都可能在就地替换后保持不变。
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def project_revision(path):
    """区分同一路径上先后放置的不同 CST 工程。副本目录、结果和日志不参与计算。"""
    if not path or not isinstance(path, (str, Path)):
        return None
    source = Path(path)
    if source.suffix.lower() != ".cst" or not source.is_file():
        return None

    def stamp():
        info = source.stat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    before = stamp()
    revision = _file_revision(source)
    if stamp() != before:
        raise ValueError("读取期间 CST 工程发生变化，请保存工程后重新读取")
    return revision


def project_identity(scope):
    """在任务运行期间固定使用启动时的工程版本。原路径可能已被另一份文件占用。"""
    if isinstance(scope, dict):
        path, revision = scope.get("cstPath"), scope.get("projectRevision")
    else:
        path, revision = scope, None
    return os.path.normcase(os.path.abspath(str(path))), revision or project_revision(path)


def check_project_revision(config):
    """对照上次读取的工程。老配置缺少摘要，保留兼容读法。"""
    expected = config.get("projectRevision")
    actual = project_revision(config.get("cstPath"))
    if expected and expected != actual:
        raise ValueError("工程文件已更换或修改，请重新读取 CST 变量并核对目标和参数范围")
    return actual


def prefer_packed_model(path):
    """副本模式只会复制 .cst，不能让旁边同名旧目录覆盖随包的模型定义。"""
    source = Path(path)
    return source.is_file() and source.suffix.lower() == ".cst" and copies_enabled()


def _valid(task_id: str) -> bool:
    return bool(task_id) and Path(task_id).name == task_id and task_id not in {".", ".."}


def copy_location(task_id: str, source_path, default_root: Optional[Path] = None) -> Path:
    """这个任务的副本在哪（只算路径，不看存不存在）。设置页填了副本目录，所有任务都放它的 <任务号> 子目录；
    没填放 default_root（混合 BO 和普通 BO 传自己的归档目录），没给 default_root 的是 PROJECT_ROOT。"""
    root = get_project_copy_dir() or (Path(default_root) if default_root is not None else PROJECT_ROOT)
    return root / task_id / Path(source_path).name


def remember_work_revision(checkpoint, work, ownership=None):
    """停止后保存实际工作文件的版本。原地运行时，CST 本身也可能已修改了源文件。"""
    if checkpoint is None or work is None:
        return
    try:
        revision = project_revision(work)
        if revision:
            snapshot = {**checkpoint.state_json, "work_revision": revision}
            if ownership is not None:
                snapshot.pop("work_owner", None)
                if ownership:
                    snapshot["work_owner"] = {"path": str(ownership["path"]), "directory": list(ownership["directory"])}
            checkpoint.state_json = snapshot
    except (ValueError, OSError):
        logger.warning("未能读取停止时的 CST 工程版本", exc_info=True)


def check_resume_project(config, checkpoint, task_id, default_root=None):
    """优先核对实际将要打开的工作文件。副本丢失时只能从匹配的源工程重建。"""
    original = config.get("projectRevision")
    saved = checkpoint.get("work_revision")
    if not original and not saved:
        raise ValueError('旧断点缺少工程摘要，无法核对模型版本。已保留原记录，请带入配置新建任务。')
    source = Path(config["cstPath"])
    use_copy = copies_enabled()
    work = copy_location(task_id, source, default_root) if use_copy else source
    if use_copy and work.is_file():
        actual = project_revision(work)
        if actual != (saved or original):
            raise ValueError("任务的 CST 工作副本已被替换或修改，已保留断点，请核对文件")
        return actual
    # 用户可能在停止后切换了副本模式。原工程或停机时由求解器保存的版本均可作为恢复来源。
    actual = project_revision(source)
    if not actual or actual not in (original, saved):
        raise ValueError("当前 CST 工程与断点不匹配，已保留历史记录，请核对源工程或恢复工作副本")
    return actual


def working_project(task_id: str, source_path, default_root: Optional[Path] = None, *,
                    expected_revision=None, ownership=None, previous_owner=None) -> str:
    """这个任务要打开的 .cst。复制并保留、复制后删除时是副本目录里的那一份（没有就复制一份，续跑沿用）；
    不复制时就是源工程本身。"""
    if not _valid(task_id):
        raise ValueError("无效的任务标识")

    def verify(path):
        if expected_revision and project_revision(path) != expected_revision:
            raise ValueError("准备任务期间 CST 文件发生变化，请核对工程后重试")

    source = Path(source_path).resolve()
    mode = get_project_copy_mode()
    if ownership is not None:
        ownership.clear()
    if mode == "none":
        verify(source)
        return str(source)
    folder = copy_location(task_id, source, default_root).parent
    folder.mkdir(parents=True, exist_ok=True)
    work = folder / source.name
    if work.is_file():
        if source.exists() and work.samefile(source):
            raise ValueError("任务副本与输入工程指向同一文件")
        verify(work)
        if (ownership is not None and mode == "clean" and expected_revision and previous_owner
                and str(work.resolve()) == previous_owner.get("path")):
            info = folder.stat()
            if previous_owner.get("directory") == [info.st_dev, info.st_ino]:
                ownership.update(path=work.resolve(), source=source, directory=(info.st_dev, info.st_ino))
        return str(work)
    cleanable = mode == "clean" and not work.with_suffix("").exists()
    with TemporaryDirectory(dir=folder) as staging:
        temporary = Path(staging) / source.name
        shutil.copyfile(source, temporary)
        verify(temporary)
        try:
            # Publish only once. A concurrent opener may already be editing its copy.
            if os.name == "nt":
                temporary.rename(work)
            else:
                os.link(temporary, work)
            if ownership is not None and cleanable:
                # 只登记本轮新建、此前没有结果目录的副本。沿用的旧副本无法确认归属时保留。
                info = folder.stat()
                ownership.update(path=work.resolve(), directory=(info.st_dev, info.st_ino), source=source)
        except FileExistsError:
            if not work.is_file() or (source.exists() and work.samefile(source)):
                raise
            verify(work)
    return str(work)


def _writable_retry(function, path, _error):
    """只读的文件先去掉只读位再删一次。"""
    os.chmod(path, stat.S_IWRITE)
    function(path)


def remove_working_project(task_id: str, source_path, default_root: Optional[Path] = None, *, ownership=None) -> bool:
    """任务成功结束后删掉它的工程副本（设置页选了“复制，成功后删除”才删）：副本目录里这一个任务的 .cst 和同名
    工程文件夹。归档目录里的其他文件和源工程都不碰。删不掉只记一条日志，不影响任务收尾。"""
    work = None
    try:
        if not _valid(task_id):
            return False
        source = Path(source_path).resolve()
        if ownership is not None:
            if not ownership or source != ownership["source"]:
                return False
            work = ownership["path"]
            info = work.parent.stat()
            if (work.parent.name != task_id or work.name != source.name or not work.is_file()
                    or work.resolve() != work or ownership["directory"] != (info.st_dev, info.st_ino)):
                logger.warning("[%s] 副本身份已变化，跳过清理", task_id)
                return False
        else:
            # 单独手工清理的兼容入口，正常任务必须提交启动时的副本凭据。
            if get_project_copy_mode() != "clean":
                return False
            work = copy_location(task_id, source, default_root)
            if not work.exists():
                return not work.with_suffix("").exists()
            if work.parent.resolve() != work.parent.absolute() or work.resolve() != work.absolute():
                return False
        try:
            if work.samefile(source):
                return False
        except OSError:
            pass
        project = work.with_suffix("")
        if project.is_dir() and not project.is_symlink() and not getattr(os.lstat(project), 'st_file_attributes', 0) & _REPARSE_POINT:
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
