"""File checks shared by the offline MAGIC readers and the archive service."""
import stat
from pathlib import Path

from .magic_source import require


def local(path, *, file=True):
    p = Path(path)
    require(p.is_absolute() and not str(p).startswith(("//", "\\\\")) and ".." not in p.parts
            and ":" not in str(p)[len(p.anchor):], "请提供本机绝对路径")
    require(p.resolve() == p.absolute() and not p.is_symlink(), "不支持链接或重定向目录")
    for entry in (p, *p.parents):
        if entry.exists():
            require(not getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                    & stat.FILE_ATTRIBUTE_REPARSE_POINT, "不支持重解析路径")
    if file:
        require(p.is_file() and p.stat().st_nlink == 1, f"文件不存在或为硬链接 · {p.name}")
    return p
