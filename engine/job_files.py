"""Keep each job's writable project separate from the selected source file."""
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory


from project_config import get_task_projects_dir

PROJECT_ROOT = get_task_projects_dir()


def refresh_project_root() -> Path:
    global PROJECT_ROOT
    PROJECT_ROOT = get_task_projects_dir()
    return PROJECT_ROOT


def working_project(task_id: str, source_path: str) -> str:
    if not task_id or Path(task_id).name != task_id or task_id in {".", ".."}:
        raise ValueError("无效的任务标识")
    source = Path(source_path).resolve()
    folder = PROJECT_ROOT / task_id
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
