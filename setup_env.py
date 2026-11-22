import os
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import dotenv_values, set_key

ENV_FILE = Path(__file__).resolve().with_name(".env")


def run_setup():
    print("\n" + "=" * 60)
    print("欢迎使用 HPM_OPT_WEB (高功率微波优化 Web 平台)")
    print("=" * 60)
    print("检测到您是首次运行项目，或者尚未配置环境变量。")
    print("我们将通过几个简单的问题帮您完成初始化...\n")

    # 1. 引导 CST 路径配置 (默认指向你本地能跑通的 D 盘路径)
    existing = dotenv_values(ENV_FILE, interpolate=False)
    default_cst = existing.get("CST_PYTHON_PATH") or r"D:\CST Studio Suite 2024\AMD64\python_cst_libraries"
    print("[1/2] 配置 CST Python 运行库路径")
    print(f"推荐的默认路径为: {default_cst}")

    while True:
        cst_path = input("请输入您的 CST 路径 (直接回车则使用默认路径):\n> ").strip()

        # 处理直接回车的情况
        if not cst_path:
            cst_path = default_cst

        # 去除用户可能不小心粘贴带进来的双引号
        cst_path = cst_path.strip('"\'')

        # 简单验证路径是否存在
        if os.path.exists(cst_path):
            print("验证通过：CST 路径有效！\n")
            break
        else:
            print("警告：未在您的电脑上找到该目录！")
            retry = input("是否确认要强制使用该未知路径？(y/n) [默认: n]: ").strip().lower()
            if retry == 'y':
                break
            print("-" * 40)

    # 2. 引导 LLM API 配置 (非强制)
    print("[2/2] 配置大语言模型 API Key (用于智能分析模块)")
    llm_key = getpass("API Key（可选，直接回车保留现有配置）: ").strip()

    # 3. 写入 .env 文件
    changes = {"CST_PYTHON_PATH": Path(cst_path).as_posix()}
    if llm_key:
        endpoint = existing.get("LLM_BASE_URL") or "https://api.openai.com/v1"
        model = existing.get("LLM_MODEL") or ""
        endpoint = input(f"API 地址（回车使用 {endpoint}）: ").strip() or endpoint
        if not model and endpoint.rstrip("/") == "https://api.openai.com/v1":
            model = "gpt-4o-mini"
        prompt = f"模型名称（回车使用 {model}）: " if model else "模型名称: "
        model = input(prompt).strip() or model
        while not model:
            model = input("请输入服务提供的模型名称: ").strip()
        changes.update(LLM_BASE_URL=endpoint, LLM_MODEL=model, LLM_API_KEY=llm_key)
    with TemporaryDirectory(dir=ENV_FILE.parent) as folder:
        staged = Path(folder) / ".env"
        if ENV_FILE.exists():
            staged.write_bytes(ENV_FILE.read_bytes())
        for key, value in changes.items():
            set_key(staged, key, value)
        staged.replace(ENV_FILE)

    print("\n配置完成！已成功为您生成 .env 环境变量文件。")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    run_setup()
