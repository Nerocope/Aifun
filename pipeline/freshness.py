"""源侧硬时间戳与时间衰减。年龄一律由真实时间戳计算，不交给模型判断。"""
from email.utils import parsedate_to_datetime

UNKNOWN = "unknown"

DEFAULT_TIME_DECAY = {
    "age_basis_by_source": {
        "github": "created_at",
        "bilibili": "pubdate",
        "modelscope": "updated_at",
        "qbitai": "pubdate",
    },
    "fresh_max_days": 180,
    "stale_max_days": 365,
    "rubric_scores": {"fresh": 5, "mid": 3, "stale": 0, "unknown": 2},
    "mid_penalty": 1,
    "stale_homepage_block": True,
    "exception": {"min_fun_score": 10, "active_within_days": 180},
    "unknown_policy": "no_penalty",
}

DEFAULT_LIVENESS = {
    "stale_after_days": 548,
    "stale_penalty": 1,
    "block_verdicts": ["abandoned"],
}


def parse_ts(v):
    """把源侧时间（epoch 秒、ISO8601、RFC2822）统一成 epoch 秒；无法解析返回 None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    if not s or s.lower() == UNKNOWN:
        return None
    try:
        return int(float(s))
    except Exception:
        pass
    try:
        dt = parsedate_to_datetime(s)
        if dt is not None:
            return int(dt.timestamp())
    except Exception:
        pass
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return None


def norm_ts(v):
    ts = parse_ts(v)
    return ts if ts is not None else UNKNOWN


def age_basis_field(item, rules=None):
    rules = rules or DEFAULT_TIME_DECAY
    ts = item.get("timestamps") or {}
    return ts.get("age_basis") or rules.get("age_basis_by_source", {}).get(item.get("source"), "")


def age_days(item, now=None, rules=None):
    """按 item.timestamps 里约定的基准字段算年龄（天）；缺失返回 None。"""
    rules = rules or DEFAULT_TIME_DECAY
    ts = item.get("timestamps") or {}
    field = age_basis_field(item, rules)
    ts_val = parse_ts(ts.get(field)) if field else None
    if ts_val is None:
        return None
    import time
    now = time.time() if now is None else now
    return max(0.0, (now - ts_val) / 86400.0)


def tier_of_age(days, rules=None):
    rules = rules or DEFAULT_TIME_DECAY
    if days is None:
        return "unknown"
    if days <= rules.get("fresh_max_days", 180):
        return "fresh"
    if days <= rules.get("stale_max_days", 365):
        return "mid"
    return "stale"


def time_score(days, rules=None):
    rules = rules or DEFAULT_TIME_DECAY
    scores = rules.get("rubric_scores") or DEFAULT_TIME_DECAY["rubric_scores"]
    return scores.get(tier_of_age(days, rules), scores.get("unknown", 2))


def is_time_exception(item, days, rules=None):
    """极少数例外：人工标记放行，或很老但最近仍在活跃更新且原趣味分达到上限。"""
    rules = rules or DEFAULT_TIME_DECAY
    if item.get("time_exception") is True:
        return True
    ex = rules.get("exception") or {}
    if days is None or not ex:
        return False
    score = (item.get("llm") or {}).get("fun_score")
    if score is None or score < ex.get("min_fun_score", 10):
        return False
    ts = item.get("timestamps") or {}
    updated = parse_ts(ts.get("updated_at")) or parse_ts(ts.get("pushed_at"))
    if updated is None:
        return False
    import time
    active_days = (time.time() - updated) / 86400.0
    return active_days <= ex.get("active_within_days", 180)


def decay_of(item, now=None, rules=None):
    """返回该条目的时间衰减信息。未知时间不惩罚。"""
    rules = rules or DEFAULT_TIME_DECAY
    days = age_days(item, now=now, rules=rules)
    tier = tier_of_age(days, rules)
    exception = tier == "stale" and is_time_exception(item, days, rules)
    penalty = 0
    if tier == "mid":
        penalty = rules.get("mid_penalty", 1)
    elif tier == "stale" and not exception:
        penalty = rules.get("stale_penalty", 99)
    homepage_ok = not (tier == "stale" and rules.get("stale_homepage_block", True) and not exception)
    if tier == "unknown" and rules.get("unknown_policy") == "block":
        homepage_ok = False
    return {
        "age_days": round(days, 1) if days is not None else UNKNOWN,
        "tier": tier,
        "exception": exception,
        "penalty": penalty,
        "homepage_ok": homepage_ok,
        "basis": age_basis_field(item, rules) or UNKNOWN,
        "tag": "时效降一档" if tier == "mid" else "",
        "reason": "",
        "verdict": "",
    }


def liveness_of(item, rules=None, now=None):
    """工具类按存活度展示：maintained 正常、stale 降权、abandoned 不进主列表（与年龄无关）。"""
    rules = rules or DEFAULT_LIVENESS
    lv = item.get("liveness") or {}
    verdict = lv.get("verdict") or "maintained"
    penalty = 0
    homepage_ok = True
    if verdict == "stale":
        penalty = rules.get("stale_penalty", 1)
    elif verdict in (rules.get("block_verdicts") or ["abandoned"]):
        penalty = 99
        homepage_ok = False
    elif verdict not in ("maintained",):
        verdict = "maintained"
    days = age_days(item, now=now)
    return {
        "age_days": round(days, 1) if days is not None else UNKNOWN,
        "tier": verdict,
        "exception": False,
        "penalty": penalty,
        "homepage_ok": homepage_ok,
        "basis": "liveness",
        "tag": "停更降权" if verdict == "stale" else "",
        "reason": lv.get("reason") or lv.get("hard_reason") or "",
        "verdict": verdict,
    }


def decision_of(item, time_rules=None, liveness_rules=None, now=None):
    """工具类走存活度，作品/视频走时间衰减。"""
    if (item.get("llm") or {}).get("category_group") == "工具":
        return liveness_of(item, rules=liveness_rules, now=now)
    return decay_of(item, rules=time_rules, now=now)
