"""离线回放工具：冻结的 P0 底本校验、逐点轨迹归一、分组结果与版本比较。

入口：
    freeze_base.py   P0 工作底本的冻结与校验（11 个已跟踪文件 + 3 个未跟踪测试）
    trajectory.py    存档与库 → 同一份逐点轨迹（去重、单位、计数、分组）
    versions.py      pre_p0 / p0 / worktree 三个版本的标识与取源
    replay.py        命令行入口，写 points.csv、groups.csv、summary.json
"""