"""LLM 服务层：OpenAI 兼容通道的统一封装，供 BO 各介入点调用。

设计红线（继承 P0 计划）:
1. 永不阻塞主流程——任何失败（无配置/超时/格式错）都降级返回 None，不抛异常进 BO 循环
2. 决策可追溯——每次调用的 prompt/回复/用量/延迟全量落盘到任务归档目录
3. 评分权外置——本层只出建议文本/JSON，不参与任何数值决策

支持项目 .env 或用户主目录的 .hpm_llm.json，可用 HPM_LLM_CONFIG 指定 JSON 文件:
{"base_url": "https://api.z.ai/api/paas/v4", "api_key": "...", "model": "glm-5.3-flash"}
可选 "fallback_models": ["glm-5.3-flash"]——主模型被 429 限流时按序切换；不填则用内置的 glm-5.3-flash。
"""

import json
import time
import urllib.request
from pathlib import Path

from project_config import read_llm_config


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
        self.available, self.base_url, self.api_key, self.model = False, None, None, None
        cfg = read_llm_config(config_path)
        if cfg:
            self.base_url, self.api_key, self.model = cfg["base_url"], cfg["api_key"], cfg.get("model")
            self.available = True
        # 429 限流时的降级模型（逐个尝试）。主模型被限流不应直接掉到纯 BO——那会让 LLM 臂
        # 后半程变成纯 BO（实验一即如此：glm-5.4 第 9 次调用起连续 10 次 429）。
        # 优先用配置里的 fallback_models；没有则用内置顺序。
        self.fallback_models = list((cfg or {}).get("fallback_models") or []) or (
            [m for m in ("glm-5.3-flash",) if m != self.model])
        self._rate_limited_until = {}     # {model: 时间戳}：被限流的模型在此时之前不再尝试
        self.log_path = None
        if task_id and run_root:
            folder = Path(run_root) / task_id / "llm"
            folder.mkdir(parents=True, exist_ok=True)
            self.log_path = folder / "llm_log.jsonl"

    RATE_LIMIT_BACKOFF = 180.0         # 被 429 后，该模型至少 3 分钟内不再尝试

    def _log(self, record):
        """写一行到任务归档的 llm_log.jsonl，同时入任务库（llm_calls 表，见 engine/llm_store.py）。
        返回库里的行号：调用方拿它把“结果怎么被采用”补到这一行上。没入成返回 None，任务照常运行。"""
        if not self.log_path:
            return None
        record = {"ts": time.time(), "task_id": self.task_id, **record}
        try:
            with open(self.log_path, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass
        from . import llm_store
        return llm_store.record(self.task_id, record,
                                meta={"note": record["fallback"]} if record.get("fallback") else None)

    def _post(self, payload, timeout):
        req = urllib.request.Request(
            self.base_url.rstrip("/") + "/chat/completions", data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=timeout)

    @staticmethod
    def _read_stream(resp):
        content, reasoning, usage = [], [], None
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
            if delta.get("reasoning_content"):     # 思考模式的推理过程单独收集，供事后分析
                reasoning.append(delta["reasoning_content"])
            if delta.get("content"):
                content.append(delta["content"])
        return "".join(content), usage, "".join(reasoning)

    def ask(self, system, user, *, thinking="disabled", effort=None, model=None, max_tokens=16384,
            temperature=0.0, timeout=600, retries=3, tag=None, want_json=True):
        """调用 LLM；成功返回 {"text","json","meta","reasoning"}，任何失败返回 None（降级）。
        effort（如 "high"）只在 thinking 启用时作为 reasoning_effort 发给接口（z.ai 的 glm 接受）。

        主模型被 429 限流时自动换备用模型（meta["fell_back"]=True，meta["model"] 是实际使用的模型），
        不会因为限流直接掉到纯 BO。
        """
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
            if effort:
                payload["reasoning_effort"] = effort
            payload["stream_options"] = {"include_usage": True}

        # 尝试顺序：主模型 → 依次各备用模型。遇到 429：记下该模型的冷却时间，立刻换下一个模型。
        # 非 429 失败（网络/超时/5xx）共用 retries+1 次预算，与单模型时相同——不拉长最坏阻塞时间；
        # 备用模型至少试一次，主模型把预算耗光（如连续超时）也不至于直接掉到纯 BO。
        now = time.time()
        primary = model or self.model
        chain = list(dict.fromkeys(m for m in [primary, *self.fallback_models] if m))
        models = [m for m in chain if self._rate_limited_until.get(m, 0) <= now]
        if not models:      # 都在冷却期：拿冷却最早到期的硬试一次，429 的代价只是一次快速失败
            models = [min(chain, key=lambda m: self._rate_limited_until.get(m, 0))]
        budget, waits = retries + 1, 0
        last_exc, used_model = None, None
        text = usage = reasoning = None
        t_start = time.time()
        for i, m in enumerate(models):
            if i:
                budget = max(budget, 1)
            while budget > 0:
                payload["model"] = m
                t0 = time.time()
                try:
                    resp = self._post(payload, timeout)
                    if payload.get("stream"):
                        text, usage, reasoning = self._read_stream(resp)
                    else:
                        data = json.loads(resp.read())
                        message = data["choices"][0]["message"]
                        text = message.get("content") or ""
                        reasoning = message.get("reasoning_content") or ""
                        usage = data.get("usage")
                    used_model = m
                    break
                except Exception as exc:  # noqa: BLE001 降级红线：网络/服务错误不上抛
                    last_exc = exc
                    if getattr(exc, "code", None) == 429:
                        self._rate_limited_until[m] = time.time() + self.RATE_LIMIT_BACKOFF
                        self._log({"tag": tag, "error": f"HTTP 429: {m} 被限流",
                                   "latency_s": round(time.time() - t0, 2),
                                   "fallback": "切换备用模型" if m != models[-1] else "无可用备用模型"})
                        break                       # 不占预算：立刻换下一个模型
                    budget -= 1
                    if budget > 0:
                        waits += 1
                        time.sleep(5.0 * waits)      # 短暂等待后重试同一模型
            if used_model:
                break
        else:
            self._log({"tag": tag, "error": f"{type(last_exc).__name__}: {last_exc}",
                       "latency_s": round(time.time() - t_start, 2)})
            return None

        result = {"text": text, "json": None, "reasoning": reasoning or "", "meta": {
            "model": used_model, "thinking": thinking, "latency_s": round(time.time() - t_start, 2),
            "usage": usage, "tag": tag, "fell_back": used_model != primary}}
        if want_json:
            try:
                result["json"] = extract_json(text)
            except ValueError as exc:
                self._log({"tag": tag, "error": f"JSON 解析失败: {exc}", "text": text,
                           "latency_s": result["meta"]["latency_s"]})
                return None
        result["meta"]["call_id"] = self._log(
            {**result["meta"], "system": system, "prompt": user, "response": text, "reasoning": result["reasoning"]})
        return result
