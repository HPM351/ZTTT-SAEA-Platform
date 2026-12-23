"""提示词只通过临时库、合成仿真记录和本地静态检索说明验证。"""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from engine import archived_slopes, lawlib, llm_hooks, precheck, tube_archive
from engine.bo_cold import ColdBO
from engine.tube_describe import valid_v_bh


def policy_for_prompt():
    return ColdBO({
        "cstPath": "synthetic/tube.cst",
        "paramsList": [
            {"name": "Va", "val": 500000, "min": 400000, "max": 600000, "opt": True},
            *[{"name": name, "val": value, "opt": False} for name, value in (
                ("cathode_r", 11.), ("anode_inner_r", 21.), ("Bz", .54))],
        ],
        "targetsList": [
            {"name": "效率 (%)", "path": "eff", "mode": "maximize", "multiplier": 100},
            {"name": "F", "path": "fft", "mode": "target", "extractMethod": "freq_peak",
             "sourceFrequencyUnit": "Hz", "multiplier": 1e-6, "target_val": 5800, "tolerance": 20},
            {"name": "功率 (MW)", "path": "power", "mode": "display_only", "multiplier": 1e-6},
        ],
        "algo": {"type": "BO-COLD", "nPop": 1, "nGen": 5, "bo": {
            "cavities": 12, "physics": {"workingRatio": {"f0": 5.75}},
        }},
    })


class AcademicPromptTests(unittest.TestCase):
    def setUp(self):
        self.policy = policy_for_prompt()
        self.policy.set_tube_parameters()

    def test_sources_and_custom_claims_are_not_credibility_percentages(self):
        base = dict(statement="假设", metric="F", mapping={"U": "Va"}, cred=.987, reviewed=True,
                    source_ref="样本甲")
        entries = [dict(base, law_id="L1", status="candidate"),
                   dict(base, law_id="L2", status="active"),
                   dict(base, law_id="L3", status="active", reviewed=False, source_ref="")]
        with patch.object(lawlib, "load_laws", return_value=entries) as load:
            text = llm_hooks._coupling_context(self.policy)
            custom = llm_hooks._coupling_context(self.policy, [["L2", "自定义规律"]])
            load.assert_called_once()
        for expected in ["L1｜候选，待验证", "来源 样本甲", "L2｜仅在所述条件下参考", "L3｜未经复核，待验证"]:
            self.assertIn(expected, text)
        self.assertNotIn("99%", text)
        self.assertIn("未经复核", custom)
        self.assertNotIn("样本甲", custom)

    def test_window_uses_one_reference_for_both_sides_of_efficiency_filter(self):
        # 原谱轴 Hz，任务读数 MHz，参考频率单独配置为 5.75 GHz。
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.sqlite"
            with closing(sqlite3.connect(path)) as db:
                db.executescript("""
                    CREATE TABLE tasks(id TEXT, config_json TEXT);
                    CREATE TABLE individuals(task_id TEXT, params_json TEXT, metrics_json TEXT);
                """)
                db.execute("INSERT INTO tasks VALUES('test', ?)", (json.dumps(self.policy.config),))
                for voltage, eff, freq in [(500000, 4.9, 5190), (510000, 5, 6030)]:
                    db.execute("INSERT INTO individuals VALUES('test', ?, ?)",
                               (json.dumps({"Va": voltage}), json.dumps({"效率 (%)": eff, "F": freq})))
                db.commit()
            with patch.object(tube_archive, "get_db_path", return_value=path):
                rows = tube_archive.load_points(self.policy, ["test"], {"n": 12})
        self.assertEqual([r["alive"] for r in rows], [False, True])
        for row, reading in zip(rows, (5.19, 6.03)):
            self.assertAlmostEqual(row["f"], reading)
            self.assertAlmostEqual(row["wr"], row["p"]["Va"] / 1000 / valid_v_bh(5.75, 21, 11, .54, 6))
        text = llm_hooks.warm_start_prompt(self.policy, {"laws": []})
        self.assertIn("频率目标 F 的任务读数乘以 0.001 后为 GHz", text)
        self.assertIn("功率 (MW) 的任务读数乘以 0.001 后为 GW", text)
        self.assertIn("与脉冲占空比无关", text)
        self.assertIn("按 5.75 GHz 评估", text)
        self.assertIn("不可将 π 模频率直接当作相邻模式频率", text)

    def test_field_or_radius_conflict_excludes_ratio_despite_all_inputs_available(self):
        p = self.policy
        for key in ("field_conflict", "radius_conflict"):
            info = {"n": 12, key: True}
            self.assertIsNone(tube_archive.wr_of(p.physical(p.anchor), 5.8, info, p))
            self.assertEqual(tube_archive.working_ratio_window_text(p, "", info, tubes=["c10"]), "")
            self.assertIsNone(precheck.working_ratio_coverage(p, p.roles, info))
            self.assertEqual(llm_hooks.working_ratio(p, {}, {**p.bh_inputs(), **info}, []), (None, False))
            with patch.object(p, key, True, create=True):
                text = llm_hooks.inrun_prompt(p, {"records": []}, {"laws": []})
                self.assertIn("工作比填 null", text)
                self.assertNotIn("引擎的工作比参考窗口", text)

    def test_bins_count_only_available_power_and_distinguish_band_and_feasibility(self):
        pts = [dict(wr=1., eff=eff, alive=eff >= 5, pw=pw, f=f)
               for eff, pw, f in [(20, 1., 5.82), (5, None, 5.8), (4, .9, 5.8)]]
        text = tube_archive.window_text(tube_archive._bin_stats(pts, (5.79, 5.81)), "合成")
        for expected in ["效率过筛 2/3", "有功率记录的 1 点功率中位数 1 GW", "过筛且频率带内 1/3", "过筛不能证明起振"]:
            self.assertIn(expected, text)
        self.assertNotIn("峰值在", text)

    def test_regression_reports_counts_instead_of_rounded_weight_sum(self):
        pts = [dict(x=[.3 + i / 200], f=5.6 + .001 * i, eff=i, pw=None, alive=i >= 5) for i in range(80)]
        with patch.object(archived_slopes, "matching_tasks", return_value=[]), \
                patch.object(tube_archive, "load_points", return_value=pts):
            slopes = tube_archive.regression_slopes(self.policy, "ignored", {})
        self.assertEqual(slopes["n_axis"], 80)
        self.assertEqual(slopes["counts"], {"F": 75, "效率 (%)": 80})
        text = archived_slopes.direction_table_text(slopes, self.policy, "合成")
        self.assertIn("F 用 75 点", text)
        self.assertIn("仅拟合效率 ≥ 5%", text)
        self.assertIn("方向不代表因果", text)
        self.assertNotIn("范围内方向可信", text)

    def test_review_uses_formatted_evidence_and_separates_confirmation_settings(self):
        from engine.kb_evidence import MANUAL, format_evidence
        base = dict(x=[.5], index=1, feasible=True, metrics={"效率 (%)": 40, "F": 5800},
                    constraints={"F": 5800}, objective=40.)
        unfixed = dict(base, x=[.6], index=2, phase="confirmation", objective=60.)
        repeated = dict(base, index=3, phase="confirmation", feasible=False, objective=39.,
                        metrics={"效率 (%)": 39, "F": 5700}, constraints={"F": 5700})
        hits = [{"source": MANUAL, "page": 27, "chapter": "x", "content": "未经审核的命中正文"}]
        evidence = format_evidence(hits, "工作比")
        self.assertTrue(evidence)
        self.assertNotEqual(evidence, format_evidence(hits, ""))
        text = llm_hooks.review_prompt(self.policy, {"records": [base, unfixed, repeated]}, hits, "工作比")
        self.assertIn(evidence, text)
        self.assertNotIn("未经审核的命中正文", text)
        self.assertIn("复算前最优可行点 #1", text)
        self.assertIn("#2 不同参数的确认阶段记录", text)
        self.assertIn("#3 最优点同参数复算，可行=False", text)
        self.assertIn("多变量同时变化不能归因于单个变量", text)
        self.assertIn("未提供最优点同参数复算记录", llm_hooks.review_prompt(
            self.policy, {"records": [base, unfixed]}, []))

    def test_spectral_sentinel_is_not_a_physical_frequency(self):
        from engine.optimization_agent import _metrics_text
        p = self.policy
        r = {"x": p.anchor, "metrics": {"F": -1, "F_side_ratio": 1, "效率 (%)": 36.34567}}
        for text in (llm_hooks.baseline_context_text(p, r), _metrics_text(r, p)):
            self.assertNotIn("F -1", text)
            self.assertNotIn("杂模比", text)
            self.assertIn("36.34567", text)
        self.assertIsNone(llm_hooks.baseline_context_text(p, dict(r, error="solve_error")))

    def test_review_marks_each_metric_origin_and_fixed_parameter_mismatch(self):
        p = self.policy
        p.archived_slopes = {"F": {"Va": -0.002}, "效率 (%)": {"Va": 0.01}}
        p.archived_slope_source = {"task": "sim_historical", "fixed_diff": {"Bz": (0.51, 0.54)}}
        records = [{"x": [.5], "metrics": {"F": 5800., "效率 (%)": 32.}},
                   {"x": [.6], "axis": 0, "metrics": {"F": 5799.}}]
        text = "\n".join(p.sensitivity_prompt_lines(records))
        self.assertIn("F: Va=-10（本轮轴向差分）", text)
        self.assertIn("效率 (%): Va=+2000（归档轴向差分）", text)
        self.assertIn("sim_historical", text)
        self.assertIn("Bz", text)

    def test_roles_do_not_imply_universal_operating_ranges(self):
        text = precheck.roles_prompt(self.policy, None, "", precheck.ROLE_HINTS, "")
        for expected in ["区分阳极腔张角", "磁通密度", "不能据此假定工程实际单位"]:
            self.assertIn(expected, text)
        for old in ["1e5–1e6", "相对论磁控管在 0.1 到几 T"]:
            self.assertNotIn(old, text)
