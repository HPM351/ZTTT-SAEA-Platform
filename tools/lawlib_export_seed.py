"""把本机在用的规律库导出成发布快照 knowledge/lawlib.seed.db，安装包从这里取（desktop\\build_release.ps1）。

只带整理好的 laws 表。law_bindings / pair_proposals（按本机管子的变量名缓存的大模型绑定和配对建议）和
law_usage（用法账本）是本机一次次运行记下来的，不进快照：表结构照搬，行清空。
本机在用的 lawlib.db 被入库规则挡着（*.db），CI 打包时只有这份快照。规律改过后跑一次：

    python tools\\lawlib_export_seed.py
"""
import argparse
import sqlite3
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "knowledge" / "lawlib.db"
TARGET = ROOT / "knowledge" / "lawlib.seed.db"
RUN_TABLES = ("law_bindings", "pair_proposals", "law_usage")     # 本机运行记下来的，快照里不留


def export_seed(source=SOURCE, target=TARGET):
    """导出快照，返回 (规律条数, 清掉的行数)。
    先写到目标旁边的临时文件，成功后再替换，中途出错不会留下半份快照；源库只读打开，不动它。"""
    source, target = Path(source), Path(target)
    if not source.is_file():
        raise FileNotFoundError(f"找不到规律库：{source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder) / "lawlib.seed.db"
        src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(staged)
            src.backup(dst)                 # 整库复制：表结构和索引都保留
            tables = {row[0] for row in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            removed = 0
            for table in RUN_TABLES:
                if table in tables:
                    removed += dst.execute("DELETE FROM " + table).rowcount
            if "sqlite_sequence" in tables:
                dst.execute("DELETE FROM sqlite_sequence")     # 自增计数回到起点，不算清掉的记录
            dst.commit()
            laws = dst.execute("SELECT COUNT(*) FROM laws").fetchone()[0] if "laws" in tables else 0
            dst.execute("VACUUM")
            dst.close()
        finally:
            src.close()
        staged.replace(target)
    return laws, removed


def main():
    parser = argparse.ArgumentParser(description="导出规律库的发布快照（只含整理好的规律）")
    parser.add_argument("--source", default=str(SOURCE), help="本机在用的规律库")
    parser.add_argument("--target", default=str(TARGET), help="快照写到哪")
    args = parser.parse_args()
    laws, removed = export_seed(args.source, args.target)
    print(f"快照已写出：{args.target}（规律 {laws} 条，清掉本机记录 {removed} 行）")


if __name__ == "__main__":
    main()
