"""管型表述方式的“读后理解”测试：同一份问题单，配三种表述各问一次 LLM，对照几何事实打分。不涉及仿真和归档。

三种表述：
  vba    —— llm_hooks.model_history_text（历史树 VBA 原文）
  table  —— tools/tube_summary.tube_summary（逐条翻译的结构表）
  geom   —— tools/tube_describe.describe + roles_text（空间采样得到的几何描述、剖面图、开口判断、波段估计、部件作用）

用法: .venv/Scripts/python.exe tools/tube_quiz.py [vba table geom]
"""
import io
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from engine import llm_hooks  # noqa: E402
from engine.llm_advisor import LLMAdvisor  # noqa: E402
import tube_describe as TD  # noqa: E402
import tube_summary as TS  # noqa: E402
import aco_fr_transplant as A  # noqa: E402

PROJECT = r"F:\cst files\ACO for report\ACO FR.cst"
QUESTIONS = """下面是一台磁控管 PIC 模型的结构描述。请只依据这段描述回答，不要用描述里没有的信息去猜；答不出就写“描述里没有”。每题一两句话，带数字。

1. 阳极有几个谐振腔？什么形式？单个腔的张角和叶片的张角各是多少？
2. 互作用空间：阳极内半径、阴极半径、间隙、轴向高度各是多少？发射区在 z 的哪一段？
3. 阴极两端有什么结构？它们的作用是什么？
4. 谐振腔在哪些位置开口通到外部（轴向还是径向，给出 z 和 r 范围）？这属于哪种输出结构（全腔提取、衍射输出、单腔耦合引出）？
5. 输出口在哪一端、多大范围？电压加在哪里、加在哪两个电极之间？磁场多大、什么方向？
6. 这根管子大概在哪个波段？给出你的估计和依据。
7. 按建模顺序列出其余每个部件（不在阴极和阳极块里的）的名称、形状、位置和作用；作用不确定就说不确定。
8. 插板（plug）和挡板（baffle）各在什么位置？从位置推测它们的作用。
9. 这段描述里哪些地方你没看懂或觉得含糊？"""

# 人工从几何核对过的答案（tools/tube_describe.py 的空间采样结果 + 建模历史）
TRUTH = {
    "1": "6 腔，扇形（叶片式），腔张角 20°，叶片张角 40°",
    "2": "阳极内半径 15.92，阴极半径 8.37，间隙 7.55，阳极高 80（z 0–80），发射区 z 20–60",
    "3": "两端有半径 18 的端帽（z −30…−20 和 100…110）；防止电子轴向逸出",
    "4": "径向：z 40–80 经外壁（r 32.55）开口到外侧真空区（到 r 60）；轴向：顶面 z=80 上方 r 15.9–24.4 开口（24.4–32.55 被 coaxial_cavity 盖住）；属于全腔提取",
    "5": "输出端口在顶部 z=280，半径 64 以内；电压在 z=−80 加在 anode_out_r 与 cathode_hold_r 之间；磁场 0.35 T 沿 z",
    "6": "S 波段（求解器范围 1–5 GHz；按手册关系估计约 3.5 GHz）",
    "7": "shell（圆筒 r 32.55–36.55，z −120–40，包住阳极下半段外壁）；plug（3 块 35° 扇形板，r 32.55–60，z 40–210，中心角 90/210/330）；coaxial_cavity（圆筒 r 24.55–32.55，z 80–280）；out_cavity（圆筒 r 60–64，z 30–280，输出区外壁）；endface1（环 r 32.55–60，z 30–40，输出区底盖）；baffle（圆盘 r ≤ 28.55，z 140–144）",
    "8": "plug 在外侧环形区 z 40–210；baffle 在 z 140–144 堵住中心通道；作用知识库里没有",
}


def representation(name):
    cfg, policy = A.aco_policy()
    if name == "vba":
        return llm_hooks.model_history_text(PROJECT, policy)
    if name == "table":
        return TS.tube_summary(PROJECT, policy)
    text, model, params = TD.describe(PROJECT, policy)
    parameters, history = TD.read_project(PROJECT)
    solids, _ = TD.build_model(history, TD.parameter_values(parameters, policy))
    return text + "\n" + "\n".join(TD.roles_text(solids))


def main():
    names = sys.argv[1:] or ["vba", "table", "geom"]
    out_dir = ROOT / "backups" / "probes" / f"tube_quiz_{time.strftime('%Y%m%d_%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    advisor = LLMAdvisor()
    for name in names:
        text = representation(name)
        (out_dir / f"{name}_input.txt").write_text(text, encoding="utf-8")
        t0 = time.time()
        result = advisor.ask("你是高功率微波器件方面的工程师，读结构描述时要逐条对照数字回答。", QUESTIONS + "\n\n===== 结构描述 =====\n" + text,
                             thinking="disabled", max_tokens=6000, timeout=300, retries=1, tag=f"tube_quiz_{name}", want_json=False)
        elapsed = time.time() - t0
        answer = (result or {}).get("text") or "（LLM 调用失败）"
        (out_dir / f"{name}_answer.txt").write_text(answer, encoding="utf-8")
        print(f"[{name}] 输入 {len(text)} 字符，LLM {elapsed:.0f} s，回答 {len(answer)} 字符，存在 {out_dir / (name + '_answer.txt')}", flush=True)
    (out_dir / "truth.json").write_text(json.dumps(TRUTH, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
