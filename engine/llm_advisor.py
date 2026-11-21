"""LLM 服务层：OpenAI 兼容通道的统一封装，供 BO 各介入点调用。

设计红线（继承 P0 计划）:
1. 永不阻塞主流程——任何失败（无配置/超时/格式错）都降级返回 None，不抛异常进 BO 循环
2. 决策可追溯——每次调用的 prompt/回复/用量/延迟全量落盘到任务归档目录
3. 评分权外置——本层只出建议文本/JSON，不参与任何数值决策

配置来源（默认 C:/Users/11363/.hpm_llm.json，可用环境变量 HPM_LLM_CONFIG 覆盖）:
{"base_url": "https://api.z.ai/api/paas/v4", "api_key": "...", "model": "glm-5.3-flash"}
"""

import json
import os
import time
import urllib.request
from pathlib import Path

DEFAULT_CONFIG = Path(os.environ.get("HPM_LLM_CONFIG", r"C:\Users\11363\.hpm_llm.json"))


def extract_json(text):
    """从回复中提取第一个 JSON 对象（容忍 markdown 代码块与前后说明文字）。"""
    text = (text or "").strip()
    if "```" in text:
        for part in text.split("```"):
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            if part.startswith("{"):
                text = part
                break
    start, depth = text.find("{"), 0
    if start < 0:
        raise ValueError("回复中未找到 JSON")
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("回复中 JSON 不完整")


class LLMAdvisor:
    """单例语义不必须；每个 BO 任务各自实例化，日志落到自己的归档目录。"""

    def __init__(self, task_id=None, run_root=None, config_path=None):
        self.task_id = task_id
        path = Path(config_path) if config_path else DEFAULT_CONFIG
        self.available, self.base_url, self.api_key, self.model = False, None, None, None
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
            self.base_url, self.api_key, self.model = cfg["base_url"], cfg["api_key"], cfg.get("model")
            self.available = bool(self.base_url and self.api_key)
        except (OSError, ValueError, KeyError):
            self.available = False
        self.log_path = None
        if task_id and run_root:
            folder = Path(run_root) / task_id / "llm"
            folder.mkdir(parents=True, exist_ok=True)
            self.log_path = folder / "llm_log.jsonl"

    def _log(self, record):
        if self.log_path:
            record = {"ts": time.time(), "task_id": self.task_id, **record}
            try:
                with open(self.log_path, "a", encoding="utf-8") as fp:
                    fp.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def _post(self, payload, timeout):
        req = urllib.request.Request(
            self.base_url.rstrip("/") + "/chat/completions", data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=timeout)

    @staticmethod
    def _read_stream(resp):
        content, usage = [], None
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            delta = (chunk.get("choices") or [{}])[0].get("delta", {})
            if delta.get("content"):
                content.append(delta["content"])
        return "".join(content), usage

    def ask(self, system, user, *, thinking="disabled", model=None, max_tokens=16384,
            temperature=0.0, timeout=600, retries=3, tag=None, want_json=True):
        """调用 LLM；成功返回 {"text","json","meta"}，任何失败返回 None（降级）。"""
        if not self.available:
            self._log({"tag": tag, "error": "LLM 配置不可用，跳过"})
            return None
        payload = {"model": model or self.model,
                   "messages": [{"role": "system", "content": system},
                                {"role": "user", "content": user}],
                   "temperature": temperature, "max_tokens": max_tokens}
        if thinking:
            payload["thinking"] = {"type": thinking}
        if thinking == "enabled":  # 长推理必须流式，避免网关空闲掐断
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}

        last_exc = None
        for attempt in range(retries + 1):
            t0 = time.time()
            try:
                resp = self._post(payload, timeout)
                if payload.get("stream"):
                    text, usage = self._read_stream(resp)
                else:
                    data = json.loads(resp.read())
                    text = (data["choices"][0]["message"].get("content") or "")
                    usage = data.get("usage")
                break
            except Exception as exc:  # noqa: BLE001 降级红线：网络/服务错误不上抛
                last_exc = exc
                time.sleep(5.0 * (attempt + 1))
        else:
            self._log({"tag": tag, "error": f"{type(last_exc).__name__}: {last_exc}",
                       "latency_s": round(time.time() - t0, 2)})
            return None

        result = {"text": text, "json": None, "meta": {
            "model": payload["model"], "thinking": thinking, "latency_s": round(time.time() - t0, 2),
            "usage": usage, "tag": tag}}
        if want_json:
            try:
                result["json"] = extract_json(text)
            except ValueError as exc:
                self._log({"tag": tag, "error": f"JSON 解析失败: {exc}", "text": text,
                           "latency_s": result["meta"]["latency_s"]})
                return None
        self._log({**result["meta"], "prompt": user, "response": text})
        return result
