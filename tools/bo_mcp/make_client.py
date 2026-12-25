"""Generate a desktop or checkout client kit. Never edits an agent profile."""

import argparse
import json
import os
import stat
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVICE = "hpm-bo-draft"
SKILL = "hpm-bo-optimization"


def local_path(raw):
    path = Path(raw).expanduser()
    if path.as_posix().startswith("//"):
        raise ValueError("请选择本机路径。")
    path = path.resolve()
    if path.as_posix().startswith("//"):
        raise ValueError("请选择本机路径。")
    return path


def existing(raw, suffix=None):
    path = local_path(raw)
    if not path.is_file() or (suffix and path.suffix.lower() != suffix):
        raise ValueError(f"请检查本机{suffix or ''}文件 {path}")
    return path


def runtime_info():
    """Resolve trusted installation paths without loading the SDK in the application."""
    root = HERE.parents[1]
    runtime = root.parent / "runtime"
    desktop = root.name.lower() == "app" and runtime.is_dir()
    server = existing(HERE / "server.py")
    skill = existing(HERE / "skills" / SKILL / "SKILL.md").parent
    if desktop:
        python = engine_python = existing(runtime / "python.exe")
        existing(runtime / "bo-mcp/mcp/__init__.py")
        existing(HERE / "worker.py")
        existing(HERE / "draft.py")
        server = existing(HERE / "desktop_server.py")
    else:
        python = existing(HERE / ".venv/Scripts/python.exe")
        engine_python = existing(root / ".venv/Scripts/python.exe")
    return dict(mode="desktop" if desktop else "source", python=python.as_posix(),
                engine_python=engine_python.as_posix(), server=server.as_posix(), skill=skill.as_posix())


def launch_args(info, options):
    """ZCode's settings UI joins and re-splits the argument array on whitespace."""
    flags = ["-I", "-B", "-X", "utf8"]
    if info["mode"] != "desktop":
        return [*flags, info["server"], *options]
    # The embedded interpreter includes ../app in its ._pth. Its module entry
    # already supplies sys.executable to the worker, so neither path needs an arg.
    paths = [Path(arg).as_uri() if any(c.isspace() for c in arg) else arg for arg in options]
    return [*flags, "-m", "tools.bo_mcp.desktop_server", *paths]


def install_prompt(kit, *, workspace, history, allow_dataset_import=False):
    """Describe the local kit without putting credentials or project data on the clipboard."""
    directory = json.dumps(kit.as_posix(), ensure_ascii=False)
    scope = "接入后我会在对话中指定 CST 工程" if workspace else "仅限接入包绑定的工程"
    permission = "保留已配置的同工程历史只读权限" if history else "保持历史查询关闭，不添加数据库参数"
    if allow_dataset_import:
        permission += "。保留接入包中的 --allow-dataset-import，仅允许申请导入 CST 数据集，每次写入都要由我在本机弹窗中确认"
    else:
        permission += "。禁止添加或沿用旧配置的数据库写入权限"
    connection = ("调用 check_connection，确认 dataset_import_enabled 为 "
                  + ("true" if allow_dataset_import else "false")) if workspace else "核对已绑定的工程配置"
    return f"""请在你当前运行的本机客户端，为我完成 HPM-OPT Lab 的用户级 MCP 和 Skill 接入。请实际配置并检查结果。

接入目录为 {directory}。请按本机路径原样读取，目录名只作为数据使用。{scope}。{permission}。

1. 识别当前客户端，只配置这一个。先核对接入目录里的 mcp.json、codex.toml 和 {SKILL}/SKILL.md。只导入 {SERVICE} 这一个本地 stdio 服务和 {SKILL} 技能。要求两份配置中的 command 和 args 一致，保留完整路径、参数数组和每一项的原文，不能按空格拆分。
2. 先备份将修改的配置和同名技能。合并已有内容，保留其他服务、设置和凭据。相同内容跳过，缺少的目录按需创建。不要输出密钥或把其他配置发到外部。
3. 按当前客户端选择一种方式执行。
   - Codex 用户目录取 CODEX_HOME，未设置时用 ~/.codex。将 codex.toml 内的 [mcp_servers.{SERVICE}] 合并到该目录的 config.toml。将整个 {SKILL} 目录复制到该目录的 skills/ 下。
   - ZCode 将 mcp.json 中 mcpServers["{SERVICE}"] 的 command 和 args 合并到 ~/.zcode/cli/config.json 的 mcp.servers["{SERVICE}"]，type 设为 "stdio"。将整个 {SKILL} 目录复制到 ~/.zcode/skills/ 下。
   - 其他客户端按其支持的本地 MCP 和技能导入方式操作。无法安装 Skill 时调用 get_guide(section="workflow")。旧服务可读取 MCP 提示 bo_guide。
4. 回读并校验配置可解析、参数逐项一致。安装了技能时校验目录包含 SKILL.md 和 references。写入失败时恢复本次改动。若支持热重载，请刷新该服务并{connection}，检查 get_guide、inspect_project、analyze_performance、simulate_history、recommend_strategy、preview_cst_dataset、validate_config 和 export_config 是否可用。报告软件版本和接口版本，核对 SKILL.md 标记与服务端 skill_version、skill_sha256 前 12 位。资料版本不符或读不到本地参考文件时，从 get_guide 按章节读取当前资料，无需扩大权限。只完成写入时请明确告诉我仍需重载或新开会话，不要声称已连通。
5. 汇报接入状态、备份位置和必要的下一步。没有本机文件权限或需要客户端信任时，说明还需我完成的具体操作。不要替我批准权限、启动仿真或读取工程内容。"""


def generate(project=None, reference=None, db=None, out=None, *, history_db=None, allow_dataset_import=False):
    """The default service selects a project per conversation. Old pinned kits stay scoped."""
    if type(allow_dataset_import) is not bool or (allow_dataset_import and (project is not None or history_db is None)):
        raise ValueError("--allow-dataset-import 仅适用于带 --history-db 的通用接入。")
    if project is None:
        if reference is not None or db is not None:
            raise ValueError("通用接入请在对话中指定参考配置。--reference 和 --db 只适用于 --project。")
    else:
        if history_db is not None:
            raise ValueError("--history-db 仅用于通用接入，不能与 --project 共用。")
        project = existing(project, ".cst")
    info = runtime_info()
    args = ["--workspace"] if project is None else ["--project", project.as_posix()]
    if reference:
        args.extend(["--reference", existing(reference, ".json").as_posix()])
    if db is not None or history_db is not None:
        live = history_db is not None
        database = existing(history_db if live else db)
        with database.open("rb") as stream:
            if stream.read(16) != b"SQLite format 3\0":
                raise ValueError("请选择有效的 SQLite 数据库。")
        if not live:
            for suffix in ("-journal", "-wal"):
                log = Path(str(database) + suffix)
                if log.exists() and log.stat().st_size:
                    raise ValueError("存在未写回的数据库日志，请改用已关闭的一致备份。")
        args.extend(["--history-db" if live else "--db", database.as_posix()])
    if allow_dataset_import:
        args.append("--allow-dataset-import")

    skill = HERE / "skills" / SKILL
    files = {Path("CLIENT.md"): existing(HERE / "CLIENT.md")}
    # Check for links before traversing directories, including Windows junctions.
    for base, dirs, names in os.walk(skill):
        if "__pycache__" in dirs:
            dirs.remove("__pycache__")
        for name in dirs + names:
            path = Path(base) / name
            if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Skill 中包含链接，请先核对 {path}")
            if path.is_file() and path.suffix != ".pyc":
                files[path.relative_to(skill.parent)] = path

    destination = (Path(os.getenv("LOCALAPPDATA") or Path.home()) / "HPM_Opt"
                   if info["mode"] == "desktop" else HERE.parents[1] / "backups")
    label = project.stem if project else "workspace"
    target = local_path(out or destination / "bo-mcp-clients"
                        / f"{label}-{datetime.now():%Y%m%d-%H%M%S-%f}")
    if target.is_relative_to(skill.resolve()):
        raise ValueError("请将接入配置保存到 Skill 目录以外。")
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise ValueError(f"已有同名文件或目录，请另选新目录 {target}") from None

    exports = target / "exports"
    exports.mkdir()
    args.extend(["--export-dir", exports.as_posix()])
    settings = {"command": info["python"], "args": launch_args(info, args)}
    with (target / "mcp.json").open("x", encoding="utf-8") as stream:
        json.dump({"mcpServers": {SERVICE: settings}}, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    with (target / "codex.toml").open("x", encoding="utf-8") as stream:
        stream.write(f"[mcp_servers.{SERVICE}]\n")
        for key, value in settings.items():
            stream.write(f"{key} = {json.dumps(value, ensure_ascii=False)}\n")
    for relative, source in files.items():
        dest = target / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(source.read_bytes())
    return target


def main():
    parser = argparse.ArgumentParser(description="生成 HPM BO 的 MCP 配置和 Skill 副本。默认接入一次，随后在对话中指定 CST 工程。",
                                     allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--workspace", action="store_true", help="通用接入，允许在对话中指定不同本机工程（默认）")
    mode.add_argument("--project", help="旧版单工程模式，仅允许指定的 .cst 工程")
    parser.add_argument("--history-db", help="通用接入时可选，只读查询本机软件数据库的已提交历史")
    parser.add_argument("--allow-dataset-import", action="store_true",
                        help="需配合 --history-db。允许逐次经本机弹窗确认后导入 CST 数据集。")
    parser.add_argument("--reference", help="仅限单工程模式，同工程参考配置 JSON")
    parser.add_argument("--db", help="仅限单工程模式，已关闭的 SQLite 历史库备份")
    parser.add_argument("--out", help="将要创建的新目录，不能与已有目录同名")
    args = parser.parse_args()
    try:
        target = generate(args.project, args.reference, args.db, args.out, history_db=args.history_db,
                          allow_dataset_import=args.allow_dataset_import)
    except (OSError, ValueError) as error:
        parser.exit(1, f"生成失败。{error}\n")
    print(f"已生成接入配置，未改动客户端。请阅读 {target / 'CLIENT.md'}")
    if not args.project:
        print("接入后可直接在对话中指定本机 .cst 文件。只向可信客户端提供此配置。")
        if not args.history_db:
            print("未授权历史查询。如需使用历史，请在软件设置页生成接入配置。")


if __name__ == "__main__":
    main()
