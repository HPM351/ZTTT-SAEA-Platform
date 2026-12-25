"""Protocol and packaging checks for local Skill copies. No solver or database."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import re
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guidance  # noqa: E402
import make_client  # noqa: E402


class GuideTests(unittest.TestCase):
    def test_version_matches_copy_and_legacy_prompt(self):
        info = guidance.version_info()
        self.assertEqual(info["app_version"], (guidance.HERE.parents[1] / "VERSION").read_text().strip())
        self.assertEqual(info["api_version"], 3)
        self.assertRegex(info["skill_sha256"], r"^[0-9a-f]{64}$")
        workflow = guidance.get_guide()["content"]
        # After editing the workflow or references, paste the expected 12 characters
        # shown by this assertion into SKILL.md. The marker itself is excluded.
        self.assertIn(f"Skill 版本 `{info['skill_version']}` · 资料摘要前缀 `{info['skill_sha256'][:12]}`", workflow)
        self.assertIn("集中确认", workflow)
        self.assertIn("必填的起振", workflow)
        self.assertIn("deviation_reasons", workflow)
        self.assertIn("get_guide", workflow)
        skill = guidance.SKILL
        legacy = [(skill / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[-1].strip()]
        legacy.extend(path.read_text(encoding="utf-8").strip() for path in sorted((skill / "references").glob("*.md")))
        self.assertEqual(guidance.full_guide(), "\n\n".join(legacy))
        self.assertEqual(guidance.get_guide("all")["content"], guidance.full_guide())
        for section in ("workflow", "strategy", "review", "cases", "all"):
            data = guidance.get_guide(section)
            self.assertEqual(data["status"], "ok")
            self.assertIn(data["content"], guidance.full_guide())
            self.assertEqual({key: data[key] for key in info}, info)

    def test_workflow_orders_evidence_and_budget_and_handles_old_clients(self):
        workflow = guidance.get_guide()["content"]
        self.assertLess(workflow.index("inspect_history()"), workflow.index("analyze_variables(draft_id)"))
        self.assertIn("未授权时跳过查库", workflow)
        self.assertIn("单点不推断范围", workflow)
        after_strategy = workflow.split("`set_strategy`", 1)[1]
        self.assertLess(after_strategy.index("simulate_history(draft_id)"), after_strategy.index("`set_budget`"))
        for token in ("耦合缝联动", "参数精度", "重新提交策略"):
            self.assertIn(token, after_strategy)
        self.assertIn("不要传 `compact`、`write_report`、`deviation_reasons`", workflow)

    def test_copy_fingerprint_stable_on_windows_and_changes_with_reference(self):
        original = guidance.version_info()["skill_sha256"]
        with TemporaryDirectory() as tmp:
            copy = Path(tmp).resolve() / "skill"
            shutil.copytree(guidance.SKILL, copy)
            with patch.object(guidance, "SKILL", copy):
                extra = copy / "references/local-only.md"
                extra.write_text("irrelevant extra file", encoding="utf-8")
                for path in copy.rglob("*.md"):
                    path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8", newline="\r\n")
                self.assertNotIn("irrelevant extra file", guidance.full_guide())
                self.assertEqual(guidance.version_info()["skill_sha256"], original)
                review = copy / "references/review.md"
                with review.open("a", encoding="utf-8") as stream:
                    stream.write("\n额外核验\n")
                self.assertNotEqual(guidance.version_info()["skill_sha256"], original)
                review.unlink()
                self.assertEqual(guidance.get_guide("review")["status"], "blocked")

    def test_show_only_requested_case_and_shared_limits(self):
        index = guidance.get_guide("cases")["content"]
        self.assertNotIn("## A", index)
        self.assertIn("当前问题", index)
        for key in "ABCDE":
            case = guidance.get_guide("cases", key.lower())["content"]
            self.assertEqual(re.findall(r"^## ([A-Z])\s", case, flags=re.MULTILINE), [key])
            self.assertIn("使用边界", case)
        for section, case_id in (("../server.py", None), ("cases", "../review"), ("review", "A"),
                                 ("cases", "Z"), ("cases", ""), ("all", "A"), ("cases", ["B"])):
            result = guidance.get_guide(section, case_id)
            self.assertEqual(result["status"], "blocked")
            self.assertNotIn("content", result)

    def test_install_prompt_covers_bootstrap_and_version_check(self):
        prompt = make_client.install_prompt(Path("kit"), workspace=True, history=True)
        for token in ("check_connection", "skill_version", "skill_sha256", "get_guide", "bo_guide"):
            self.assertIn(token, prompt)


if __name__ == "__main__":
    unittest.main()
