"""LLM 服务层：OpenAI 兼容通道的统一封装，供 BO 各介入点调用。

设计红线（继承 P0 计划）:
1. 永不阻塞主流程——任何失败（无配置/超时/格式错）都降级返回 None，不抛异常进 BO 循环
2. 决策可追溯——每次调用的 prompt/回复/用量/延迟全量落盘到任务归档目录
3. 评分权外置——本层只出建议文本/JSON，不参与任何数值决策

支持项目 .env 或用户主目录的 .hpm_llm.json，可用 HPM_LLM_CONFIG 指定 JSON 文件:
{"base_url": "https://api.z.ai/api/paas/v4", "api_key": "...", "model": "glm-5.3-flash"}
可选 "fallback_models": ["glm-5.3-flash"]——主模型被 429 限流、或者回复是乱码时按序切换；不填则用内置的 glm-5.3-flash。
可选 "maxSeconds": 720——一次调用（含重试和备用模型）的总时长上限，不给按 DEFAULT_MAX_SECONDS。
"""

import json
import math
import socket
import threading
import time
import urllib.request
from pathlib import Path

from project_config import read_llm_config
from . import llm_garble

DEFAULT_MAX_SECONDS = 720.0     # 一次调用（含重试和备用模型）的总时长上限。12-11 之前正常调用最长 481 秒，
                                 # 乱码的那几次拖到 30 分钟（流一直不停，按“多久没收到数据”算的超时管不着）
WAIT_REPORT_EVERY = 30.0        # 等的过程中每隔这么久告诉调用方一次已经等了多久
SUPERVISE_TICK = 1.0            # 盯着总时长上限的线程每隔这么久看一次表


class CallTooLong(Exception):
    """这次调用用完了总时长。"""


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
    start = text.find("{")
    if start < 0:
        raise ValueError("回复中未找到 JSON")

    def finite_number(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("回复中含非有限数值")
        return value

    decoder = json.JSONDecoder(parse_constant=finite_number, parse_float=finite_number)
    return decoder.raw_decode(text, idx=start)[0]


def _close_quietly(resp):
    try:
        resp.close()
    except Exception:  # noqa: BLE001
        pass


def _cut_off(resp):
    """把回复的连接掐断，读的线程才会从阻塞里出来。Windows 上 close() 会被另一个线程正卡着的 recv 拖住
    （12-11 实测：流中途不出声时，close() 要等到对方关连接才返回），所以先 shutdown、再 close，
    整个放在单独的线程里做，盯时间的线程不等它。"""
    try:
        resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
    except Exception:  # noqa: BLE001 拿不到底层 socket 或者已经断了：交给 close
        pass
    _close_quietly(resp)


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
        try:
            self.max_seconds = float((cfg or {}).get("maxSeconds") or DEFAULT_MAX_SECONDS)
        except (TypeError, ValueError):
            self.max_seconds = DEFAULT_MAX_SECONDS
        if not math.isfinite(self.max_seconds) or self.max_seconds <= 0:
            self.max_seconds = DEFAULT_MAX_SECONDS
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
    def _read_stream(resp, watch=None):
        """把流式回复读完。给了 watch 就边读边查乱码（engine/llm_garble.py），是乱码当场抛 Garbled。"""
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
            thought, said = delta.get("reasoning_content"), delta.get("content")
            if thought:                 # 思考模式的推理过程单独收集，供事后分析
                reasoning.append(thought)
            if said:
                content.append(said)
            if watch is not None:
                watch.feed(thought or said or "")
        return "".join(content), usage, "".join(reasoning)

    def _fetch(self, payload, timeout, watch, holder):
        """发请求、读回复，在读线程里跑。拿到的回复先放进 holder（到了总时长上限，_cut_off 要掐的就是它）；
        读完由读的线程自己关——它还卡着的时候别的线程去关会被拖住，见 _cut_off。"""
        resp = self._post(payload, timeout)
        holder.append(resp)
        try:
            if payload.get("stream"):
                return self._read_stream(resp, watch)
            return resp.read()
        finally:
            _close_quietly(resp)

    @staticmethod
    def _supervised(deadline, on_wait, read, cut):
        """在另一个线程里读回复（read()），这个线程盯着总时长上限：到了时间就在单独的线程里把回复掐断（cut），
        读的线程随之报错退出。读线程里抛出来的异常（网络错误、乱码）原样交给调用方。
        等的过程中按 WAIT_REPORT_EVERY 调 on_wait(已等的秒数)。"""
        done, box = threading.Event(), {}

        def worker():
            try:
                box["value"] = read()
            except BaseException as exc:  # noqa: BLE001 读线程里的任何异常都要原样交给调用方
                box["error"] = exc
            finally:
                done.set()

        threading.Thread(target=worker, daemon=True, name="llm-read").start()
        start, reported = time.monotonic(), None
        while not done.wait(SUPERVISE_TICK):
            waited = time.monotonic() - start
            if time.monotonic() >= deadline:
                threading.Thread(target=cut, daemon=True, name="llm-abort").start()
                raise CallTooLong()
            if on_wait is not None and (reported is None or waited - reported >= WAIT_REPORT_EVERY):
                reported = waited
                try:
                    on_wait(waited)
                except Exception:  # noqa: BLE001 进度报不出去不影响这次调用
                    pass
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def ask(self, system, user, *, thinking="disabled", effort=None, model=None, max_tokens=16384,
            temperature=0.0, timeout=600, retries=3, tag=None, want_json=True, max_seconds=None, on_wait=None):
        """调用 LLM；成功返回 {"text","json","meta","reasoning"}，任何失败返回 None（降级）。
        effort（如 "high"）只在 thinking 启用时作为 reasoning_effort 发给接口（z.ai 的 glm 接受）。

        主模型被 429 限流、或者回复是乱码（engine/llm_garble.py：流式读到开头几百字就看出来，当场断开）时自动换备用模型
        （meta["fell_back"]=True，meta["model"] 是实际使用的模型），不会因为限流直接掉到纯 BO。
        max_seconds 是这次调用的总时长上限（含重试和备用模型；不给按配置的 maxSeconds，默认 720 秒）：流一直不停、
        或者中途停住不动，到时间就放弃，返回 None。timeout 仍是“多久没收到数据算超时”。
        on_wait：给了的话，等的过程中每 30 秒调一次 on_wait(已经等了的秒数)，给页面报进度。
        """
        if not self.available:
            self._log({"tag": tag, "error": "LLM 配置不可用，跳过"})
            return None
        try:
            limit = float(self.max_seconds if max_seconds is None else max_seconds)
        except (TypeError, ValueError):
            limit = self.max_seconds
        if not math.isfinite(limit) or limit <= 0:
            limit = self.max_seconds
        deadline = time.monotonic() + limit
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

        # 尝试顺序：主模型 → 依次各备用模型。遇到 429 或乱码：立刻换下一个模型，不占重试预算。
        # 别的失败（网络/超时/5xx）共用 retries+1 次预算，与单模型时相同——不拉长最坏阻塞时间；
        # 备用模型至少试一次，主模型把预算耗光（如连续超时）也不至于直接掉到纯 BO。
        now = time.time()
        primary = model or self.model
        chain = list(dict.fromkeys(m for m in [primary, *self.fallback_models] if m))
        models = [m for m in chain if self._rate_limited_until.get(m, 0) <= now]
        if not models:      # 都在冷却期：拿冷却最早到期的硬试一次，429 的代价只是一次快速失败
            models = [min(chain, key=lambda m: self._rate_limited_until.get(m, 0))]
        budget, waits = retries + 1, 0
        last_exc, used_model = None, None
        own_line = False            # 最后一次失败已经单独记过一行（乱码）时，循环走完不再记一行总的
        text = usage = reasoning = None
        t_start = time.time()
        for i, m in enumerate(models):
            if i:
                budget = max(budget, 1)
            while budget > 0:
                if time.monotonic() >= deadline:
                    self._log({"tag": tag, "error": f"总时长已到上限（{limit:.0f} 秒），放弃这次调用",
                               "latency_s": round(time.time() - t_start, 2)})
                    return None
                payload["model"] = m
                t0 = time.time()
                try:
                    watch, holder = llm_garble.Watch(), []
                    got = self._supervised(deadline, on_wait,
                                           lambda: self._fetch(payload, timeout, watch, holder),
                                           lambda: holder and _cut_off(holder[0]))
                    if payload.get("stream"):
                        text, usage, reasoning = got
                    else:
                        data = json.loads(got)
                        message = data["choices"][0]["message"]
                        text = message.get("content") or ""
                        reasoning = message.get("reasoning_content") or ""
                        usage = data.get("usage")
                        llm_garble.check(f"{reasoning}\n{text}")
                    used_model = m
                    break
                except llm_garble.Garbled as exc:
                    # 同一句话让同一个模型再想一遍多半还是乱码：不重试，换下一个模型
                    last_exc, own_line = exc, True
                    self._log({"tag": tag, "model": m, "error": f"回复是乱码，已断开：{exc.reason}", "response": exc.sample,
                               "latency_s": round(time.time() - t0, 2),
                               "fallback": "切换备用模型" if m != models[-1] else "无可用备用模型"})
                    break
                except CallTooLong:
                    self._log({"tag": tag, "model": m, "error": f"总时长已到上限（{limit:.0f} 秒），放弃这次调用",
                               "latency_s": round(time.time() - t_start, 2)})
                    return None
                except Exception as exc:  # noqa: BLE001 降级红线：网络/服务错误不上抛
                    last_exc, own_line = exc, False
                    if getattr(exc, "code", None) == 429:
                        self._rate_limited_until[m] = time.time() + self.RATE_LIMIT_BACKOFF
                        self._log({"tag": tag, "error": f"HTTP 429: {m} 被限流",
                                   "latency_s": round(time.time() - t0, 2),
                                   "fallback": "切换备用模型" if m != models[-1] else "无可用备用模型"})
                        break                       # 不占预算：立刻换下一个模型
                    budget -= 1
                    if budget > 0:
                        waits += 1
                        time.sleep(min(5.0 * waits, max(0.0, deadline - time.monotonic())))      # 短暂等待后重试同一模型
            if used_model:
                break
        else:
            # 乱码已经逐个模型记过一行（带原文开头），这里不再重复记
            if not own_line:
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
                self._log({**result["meta"], "error": f"JSON 解析失败: {exc}", "system": system,
                           "prompt": user, "response": text, "reasoning": result["reasoning"]})
                return None
        result["meta"]["call_id"] = self._log(
            {**result["meta"], "system": system, "prompt": user, "response": text, "reasoning": result["reasoning"]})
        return result
