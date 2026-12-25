"""Read versioned BO guidance from the installed application. No project, database or SDK needed."""
from hashlib import sha256
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parent
SKILL = HERE / "skills" / "hpm-bo-optimization"
API_VERSION = 3
# Fixed order matches the legacy bo_guide prompt. User input is never part of a path.
_FILES = {"workflow": "SKILL.md", "cases": "references/cases.md",
          "review": "references/review.md", "strategy": "references/strategy.md"}
_MARKER = re.compile(r"^Skill 版本 `([0-9.]+)` · 资料摘要前缀 `[a-f0-9]{12}`$", re.MULTILINE)


def _documents():
    docs = {}
    for section, name in _FILES.items():
        path = SKILL / name
        if path.resolve(strict=True) != path:
            raise ValueError("配套资料路径异常，请检查安装。")
        body = path.read_text(encoding="utf-8-sig").strip()
        if section == "workflow":
            body = body.split("---", 2)[-1].strip()
        docs[section] = body
    return docs


def full_guide():
    return "\n\n".join(_documents().values())


def _versions(docs):
    # Normalize line endings and omit the checksum label itself. A copied SKILL.md
    # contains a short fingerprint, so comparing it requires no client-side shell.
    marker = _MARKER.search(docs["workflow"])
    if marker is None:
        raise ValueError("Skill 缺少版本标记，请检查安装。")
    body = _MARKER.sub("", "\n\n".join(docs.values()))
    version = HERE.parents[1] / "VERSION"
    packaged = (HERE.parents[1].name.lower() == "app" and
                Path(sys.executable).resolve() == HERE.parents[2] / "runtime/python.exe")
    return {"app_version": version.read_text(encoding="utf-8-sig").strip() if version.is_file() else None,
            "service_mode": "desktop" if packaged else "source",
            "api_version": API_VERSION, "skill_version": marker[1],
            "skill_sha256": sha256(body.encode("utf-8")).hexdigest()}


def version_info():
    return _versions(_documents())


def _case(docs, case_id):
    sections = re.split(r"^## ", docs["cases"], flags=re.MULTILINE)
    cases = {}
    for section in sections[1:]:
        heading = section.split(maxsplit=1)[0]
        cases[heading] = "## " + section.strip()
    if case_id is None:
        return sections[0].strip()
    if not isinstance(case_id, str) or not re.fullmatch("[a-zA-Z]", case_id) or case_id.upper() not in cases:
        raise ValueError("请从案例索引选择单个编号。")
    return cases[case_id.upper()] + "\n\n" + cases["使用边界"]


def get_guide(section: str = "workflow", case_id: str | None = None) -> dict:
    """Read workflow, strategy, review, the cases index or one case, or the complete guide."""
    if not isinstance(section, str) or (section not in _FILES and section != "all"):
        return {"status": "blocked", "errors": ["请选择 workflow、strategy、cases、review 或 all。"]}
    if case_id is not None and section != "cases":
        return {"status": "blocked", "errors": ["只有 cases 支持 case_id。"]}
    try:
        docs = _documents()
        info = _versions(docs)
        if section == "cases":
            content = _case(docs, case_id)
        elif section == "all":
            content = "\n\n".join(docs.values())
        else:
            content = docs[section]
        return {"status": "ok", "section": section, "content": content, **info}
    except (OSError, UnicodeError, RuntimeError, KeyError):
        return {"status": "blocked", "errors": ["无法读取完整的配套资料，请检查安装。"]}
    except ValueError as exc:
        return {"status": "blocked", "errors": [str(exc)]}
