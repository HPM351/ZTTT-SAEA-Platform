"""各只读渠道共享的读数和复核关系，不更改持久化原值。"""
from .bo_cold import FREQUENCY_METHODS


def display_metrics(config, metrics):
    cleaned = dict(metrics) if isinstance(metrics, dict) else {}
    for target in config.get("targetsList") or ():
        if not isinstance(target, dict) or target.get("extractMethod") not in FREQUENCY_METHODS:
            continue
        key = target.get("name")
        value = cleaned.get(key)
        if isinstance(value, (int, float)) and value <= 0:
            cleaned[key] = None
    return cleaned


def audit_of(row):
    audit = (row.metrics_json or {}).get("_bo") if isinstance(row.metrics_json, dict) else None
    return audit if isinstance(audit, dict) else {}


def review_links(config, rows):
    """按落库顺序区分追加前后的复核，无法追溯的旧点不猜测对应设计。"""
    links, designs = {}, {}
    seen = 0
    prior = config.get("bo_prior_confirmations")
    prior = prior if type(prior) is int and prior > 0 else 0
    boundaries = [e["completed"] for e in config.get("extend") or ()
                  if isinstance(e, dict) and type(e.get("completed")) is int]
    for row in sorted(rows, key=lambda r: (r.gen_index or 0, r.id or 0)):
        audit = audit_of(row)
        meta = {}
        reuse = audit.get("reuse")
        if isinstance(reuse, dict):
            meta.update({"历史来源": reuse.get("source"), "来源位置": reuse.get("source_index")})
        if audit.get("phase") == "confirmation":
            index = audit.get("candidate_index")
            candidate = designs.get(index) if type(index) is int else None
            same = None
            if candidate and row.params_json and isinstance(row.params_json, dict):
                same = candidate == row.params_json
            previous = seen < prior or bool(boundaries and row.gen_index <= boundaries[-1])
            meta.update({"候选点号": index, "同参数复核": same, "复核阶段": "此前" if previous else "本轮"})
            if boundaries:
                meta["复核轮次"] = 1 + sum(row.gen_index > end for end in boundaries)
            elif not prior:
                meta["复核轮次"] = 1
            seen += 1
        else:
            designs[row.gen_index] = row.params_json
        if meta:
            links[row.id] = meta
    return links
