# -*- coding: utf-8 -*-
"""工具存活度评估：硬信号优先（archived / 18 个月无提交或更新 / 体验链接不可达），
其余再让模型基于硬信号 + README 维护声明/版本记录判 maintained/stale/abandoned，必须给依据。
结果写入 data/items.json 的 liveness 字段，并输出 data/liveness_report.json。
"""
import argparse, json, os, re, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import freshness  # noqa: E402
import enrich  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
STALE_DAYS = 548  # 18 个月


def http_get(url, headers=None, timeout=20, retries=2):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(400000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, ""
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(1.2 * (i + 1))
    return None, f"{type(last).__name__}: {last}"


def gh_headers():
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    h = {"Accept": "application/vnd.github+json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def check_url(url, timeout=12):
    st, body = http_get(url, timeout=timeout, retries=1)
    if st is None:
        return False, body[:120]
    if 200 <= st < 400:
        return True, f"http_{st}"
    return False, f"http_{st}"


def demo_urls(item):
    note = (item.get("llm") or {}).get("access_note") or ""
    urls = re.findall(r"https?://[^\s，。；)）]+", note)
    out = []
    for u in urls:
        u = u.rstrip(".,;")
        if "github.com" in u and item["source"] == "github":
            continue
        if u not in out:
            out.append(u)
    return out


def fetch_signals(item):
    """抓源侧硬信号 + 原文片段。"""
    src, sid = item["source"], item["source_id"]
    sig = {"source": src, "archived": "unknown", "last_commit_at": "unknown", "pushed_at": "unknown",
           "updated_at": "unknown", "link_ok": "unknown", "link_note": "", "demo_urls": [], "excerpt": ""}
    try:
        if src == "github":
            st, body = http_get(f"https://api.github.com/repos/{sid}", gh_headers(), timeout=25)
            if st != 200:
                sig.update({"link_ok": False, "link_note": f"github_repo_http_{st}"})
                return sig
            repo = json.loads(body)
            sig["archived"] = bool(repo.get("archived"))
            sig["pushed_at"] = freshness.norm_ts(repo.get("pushed_at"))
            sig["updated_at"] = freshness.norm_ts(repo.get("updated_at"))
            sig["repo_description"] = repo.get("description") or ""
            sig["stars"] = repo.get("stargazers_count")
            st2, body2 = http_get(f"https://api.github.com/repos/{sid}/commits?per_page=1", gh_headers(), timeout=25)
            if st2 == 200:
                try:
                    c = json.loads(body2)[0].get("commit") or {}
                    dt = (c.get("committer") or {}).get("date") or (c.get("author") or {}).get("date")
                    sig["last_commit_at"] = freshness.norm_ts(dt)
                except Exception:
                    pass
            # README 片段（模型判断维护状态用）
            st3, body3 = http_get(f"https://api.github.com/repos/{sid}/readme",
                                  {**gh_headers(), "Accept": "application/vnd.github.raw"}, timeout=25, retries=1)
            if st3 == 200:
                sig["excerpt"] = body3[:2200]
            else:
                sig["excerpt"] = (sig.get("repo_description") or item.get("summary") or "")[:1200]
            # 体验链接可达性
            sig["link_ok"] = True
            demos = demo_urls(item)
            sig["demo_urls"] = demos
            for u in demos:
                ok, note = check_url(u)
                if not ok:
                    sig["link_ok"] = False
                    sig["link_note"] = f"demo_unreachable:{u} {note}"
                    break
        elif src == "modelscope":
            st, body = http_get(f"https://modelscope.cn/api/v1/studio/{sid}", timeout=25)
            if st != 200:
                sig.update({"link_ok": False, "link_note": f"studio_api_http_{st}"})
                return sig
            d = (json.loads(body).get("Data") or {})
            if not d:
                sig.update({"link_ok": False, "link_note": "studio_data_null"})
                return sig
            sig["updated_at"] = freshness.norm_ts(d.get("LastUpdatedTime"))
            sig["created_at"] = freshness.norm_ts(d.get("CreatedTime"))
            sig["status"] = d.get("Status")
            sig["need_login"] = bool(d.get("NeedLogin"))
            readme = re.sub(r"<[^>]+>", " ", d.get("ReadMeContent") or "")
            readme = re.sub(r"\s+", " ", readme).strip()
            sig["excerpt"] = (readme or d.get("Description") or item.get("summary") or "")[:2200]
            if d.get("NeedLogin"):
                sig.update({"link_ok": False, "link_note": "need_login"})
            elif d.get("Status") not in ("Running", "Deployed"):
                sig.update({"link_ok": False, "link_note": f"status_{d.get('Status')}"})
            else:
                sig["link_ok"] = True
        else:
            # B 站等非工具来源：仅记录硬时间，不做存活度判定
            sig["updated_at"] = "unknown"
            sig["excerpt"] = (item.get("summary") or "")[:1000]
    except Exception as e:
        sig["fetch_error"] = f"{type(e).__name__}: {e}"
        if sig.get("link_ok") == "unknown":
            sig["link_ok"] = False
            sig["link_note"] = f"fetch_error:{type(e).__name__}"
    return sig


def hard_verdict(item, sig, now):
    if sig.get("link_ok") is False:
        return "unavailable", f"体验链接不可达：{sig.get('link_note') or sig.get('fetch_error') or 'error'}"
    if sig.get("archived") is True:
        return "abandoned", "GitHub archived=true（仓库已归档废弃）"
    if item["source"] in ("github", "modelscope"):
        ts = freshness.parse_ts(sig.get("last_commit_at")) or freshness.parse_ts(sig.get("updated_at"))
        if item["source"] == "github" and ts is None:
            ts = freshness.parse_ts(sig.get("pushed_at"))
        if ts is not None:
            days = max(0.0, (now - ts) / 86400.0)
            if days > STALE_DAYS:
                field = "最后提交" if item["source"] == "github" else "魔搭更新"
                return "stale", f"{field}距今 {days:.0f} 天（>{STALE_DAYS} 天，长期停更）"
    return "ok", ""


LIVE_PROMPT = """你是内容站编辑。请判断这个工具（或作品）现在是否还“活着”。硬信号由程序抓取，优先级最高；模型只能在硬信号未判死时，依据原文里的明确维护声明/版本记录做剩余判断。

硬信号（可信）：
{signals}

原文片段（README / 描述 / 版本记录）：
{excerpt}

判定档位：
- abandoned：原文明确声明已废弃/停止维护/不再更新，或 GitHub archived=true；
- stale：原文明确声明长期停更/不再维护/已迁移到别处；没有明确声明时不要判 stale；
- maintained：最近仍有提交或更新，或原文有持续维护、新版本、更新日志等声明。

硬性要求：
1. 如果 hard 信号显示 last_activity_days <= 548 且未 archived、链接可达，默认必须判 maintained；
2. 只有原文片段里出现明确的“停止维护/不再更新/废弃/deprecated/no longer maintained/moving on”等声明，才允许判 stale 或 abandoned，并在 evidence 里逐字引用该句；
3. 禁止因为“感觉很久/超过一年/超过18个月”下结论；last_activity_days 数值以硬信号为准，不得编造年份或日期；
4. evidence 必须给出可核对依据（原文引用或硬信号字段与数值）。

只输出 JSON：{{"verdict": "maintained 或 stale 或 abandoned", "evidence": "原文引用或硬信号依据", "reason": "30~60字判断说明"}}
"""

STOP_RE = re.compile(
    r"停止维护|不再更新|不再维护|停止开发|不再开发|废弃|已迁移|迁移到|deprecated|no longer maintained|"
    r"unmaintained|end of life|sunset|discontinued|moving on|moved to", re.I)


def hard_basis(sig, days):
    ts_txt = "unknown"
    if days is not None:
        ts_txt = f"last_activity_days={days:.1f}（<=548）"
    return f"硬信号：{ts_txt}，archived={sig.get('archived')}，link_ok={sig.get('link_ok')}"


def llm_verdict(item, sig, provider):
    signals = {k: sig.get(k) for k in ("source", "archived", "last_commit_at", "pushed_at", "updated_at",
                                       "link_ok", "link_note", "status", "need_login", "stars", "demo_urls")}
    now = time.time()
    ts = freshness.parse_ts(sig.get("last_commit_at")) or freshness.parse_ts(sig.get("updated_at")) or \
        freshness.parse_ts(sig.get("pushed_at"))
    days = round((now - ts) / 86400.0, 1) if ts else None
    signals["last_activity_days"] = days if days is not None else "unknown"
    excerpt = sig.get("excerpt") or ""
    prompt = LIVE_PROMPT.format(signals=json.dumps(signals, ensure_ascii=False), excerpt=excerpt[:2200])
    last_err = ""
    for attempt in range(2):
        err, res = None, None
        for _ in range(3):
            try:
                res = enrich.chat(provider, prompt if attempt == 0 else prompt + "\n上次回答因依据不足被拒绝，请严格按硬性要求重答。",
                                  max_tokens=500)
                break
            except Exception as e:
                err = e
                time.sleep(2)
        if res is None:
            last_err = f"{type(err).__name__}: {err}"
            continue
        verdict = str(res.get("verdict") or "").strip().lower()
        evidence = str(res.get("evidence") or "").strip()
        reason = str(res.get("reason") or "").strip()
        if verdict not in ("maintained", "stale", "abandoned"):
            last_err = f"invalid_verdict:{verdict}"
            continue
        if not evidence:
            last_err = "missing_evidence"
            continue
        if verdict in ("stale", "abandoned"):
            # 非硬信号判死时，只有原文明确停更/废弃声明才能支持 stale/abandoned
            if not (STOP_RE.search(evidence) and STOP_RE.search(excerpt)):
                last_err = "no_explicit_stop_evidence"
                continue
        else:
            # maintained：拒绝编造年份或与活跃硬信号矛盾的“超过18个月”
            years = re.findall(r"20\d{2}", evidence)
            bad_year = any(y not in excerpt for y in years)
            bad_age = (days is not None and days <= 548 and
                       re.search(r"超过\s*(18|一?年半)|已?超过一年半", evidence))
            if bad_year or bad_age:
                # 保留模型判断，但依据换成可核对的硬信号
                evidence = hard_basis(sig, days)
        return {"verdict": verdict, "evidence": evidence, "reason": reason}, ""
    return None, last_err


def evaluate_one(item, provider, now, reuse=False):
    if reuse and isinstance(item.get("liveness"), dict) and item["liveness"].get("signals"):
        sig = item["liveness"]["signals"]
    else:
        sig = fetch_signals(item)
    hv, hreason = hard_verdict(item, sig, now)
    rec = {
        "signals": sig,
        "hard_verdict": hv,
        "hard_reason": hreason,
        "verdict": None,
        "verdict_source": None,
        "evidence": "",
        "reason": hreason,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if hv == "unavailable":
        rec.update({"verdict": "abandoned", "verdict_source": "hard_signal"})
    elif hv == "abandoned":
        rec.update({"verdict": "abandoned", "verdict_source": "hard_signal"})
    elif hv == "stale":
        rec.update({"verdict": "stale", "verdict_source": "hard_signal"})
    else:
        # 硬信号未判死，交给模型；B 站作品未纳入存活度判定
        if item["source"] not in ("github", "modelscope"):
            rec.update({"verdict": "unknown", "verdict_source": "skipped"})
        elif provider is None:
            rec.update({"verdict": "maintained", "verdict_source": "fallback", "evidence": "硬信号未见停更"})
        else:
            v, err = llm_verdict(item, sig, provider)
            if v:
                rec.update({"verdict": v["verdict"], "verdict_source": "llm",
                            "evidence": v["evidence"], "reason": v["reason"]})
            else:
                ts = freshness.parse_ts(sig.get("last_commit_at")) or freshness.parse_ts(sig.get("updated_at")) or \
                    freshness.parse_ts(sig.get("pushed_at"))
                days = round((now - ts) / 86400.0, 1) if ts else None
                rec.update({"verdict": "maintained", "verdict_source": "fallback",
                            "evidence": hard_basis(sig, days) + f"；原文未见停更/废弃声明（模型未给出合规依据: {err}）",
                            "reason": "硬信号未判死且原文无明确停更声明，按规则保守维持"})
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", default=str(ROOT / "data" / "items.json"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--provider", default=None)
    ap.add_argument("--scope", choices=["pub", "all"], default="pub")
    ap.add_argument("--reuse-signals", action="store_true", help="复用 items.json 里已有的硬信号，只重跑模型判定")
    args = ap.parse_args()
    items = json.loads(Path(args.items).read_text(encoding="utf-8"))
    if args.scope == "pub":
        ids = [i["id"] for i in items if i.get("llm", {}).get("relevant") is True and i.get("status") != "rejected"]
    else:
        ids = [i["id"] for i in items if i.get("llm", {}).get("relevant") is True]
    by_id = {i["id"]: i for i in items}
    provider = enrich.resolve_provider(args.provider)
    now = time.time()
    print(f"[liveness] items={len(ids)} provider={provider['name']} workers={args.workers}")
    results = {}
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(evaluate_one, by_id[i], provider, now, args.reuse_signals): i for i in ids}
        for n, f in enumerate(as_completed(futs), 1):
            i = futs[f]
            try:
                rec = f.result()
            except Exception as e:
                rec = {"signals": {}, "hard_verdict": "error", "hard_reason": f"{type(e).__name__}: {e}",
                       "verdict": "maintained", "verdict_source": "fallback", "evidence": "",
                       "reason": "evaluate failed", "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            results[i] = rec
            by_id[i]["liveness"] = rec
            if n % 10 == 0 or n == len(ids):
                print(f"[{n}/{len(ids)}] done last={i} hard={rec['hard_verdict']} verdict={rec['verdict']}", flush=True)
    Path(args.items).write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")

    # 报告：工具三档 + 作品反例检查
    tools = [by_id[i] for i in ids if by_id[i]["llm"].get("category_group") == "工具"]
    works = [by_id[i] for i in ids if by_id[i]["llm"].get("category_group") != "工具"]
    from collections import Counter
    report = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "model": provider["model"],
        "stale_days": STALE_DAYS,
        "evaluated_total": len(ids),
        "tools_total": len(tools),
        "tool_verdicts": dict(Counter(t["liveness"]["verdict"] for t in tools)),
        "tool_hard_verdicts": dict(Counter(t["liveness"]["hard_verdict"] for t in tools)),
        "tool_by_source_verdict": {
            s: dict(Counter(t["liveness"]["verdict"] for t in tools if t["source"] == s))
            for s in sorted({t["source"] for t in tools})
        },
        "tool_details": [{
            "id": t["id"], "title": t["llm"].get("title_zh"), "source": t["source"],
            "verdict": t["liveness"]["verdict"], "hard_verdict": t["liveness"]["hard_verdict"],
            "hard_reason": t["liveness"]["hard_reason"], "verdict_source": t["liveness"]["verdict_source"],
            "evidence": t["liveness"]["evidence"], "reason": t["liveness"]["reason"],
            "age_days": round(freshness.age_days(t) or 0, 1),
            "signals": {k: t["liveness"]["signals"].get(k) for k in
                        ("archived", "last_commit_at", "pushed_at", "updated_at", "link_ok", "link_note")},
        } for t in tools],
        "works_evaluated": len(works),
        "works_verdicts": dict(Counter(w["liveness"]["verdict"] for w in works)),
        "works_active_but_age_blocked": [{
            "id": w["id"], "title": w["llm"].get("title_zh"), "verdict": w["liveness"]["verdict"],
            "hard_verdict": w["liveness"]["hard_verdict"],
            "hard_reason": w["liveness"]["hard_reason"],
            "evidence": w["liveness"]["evidence"],
            "age_days": round(freshness.age_days(w) or 0, 1),
            "last_activity_days": w["liveness"]["signals"].get("last_activity_days"),
            "pushed_at": w["liveness"]["signals"].get("pushed_at"),
            "updated_at": w["liveness"]["signals"].get("updated_at"),
        } for w in works if w["liveness"]["verdict"] == "maintained" and (freshness.age_days(w) or 0) > 365],
    }
    (ROOT / "data" / "liveness_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in ("tool_details", "works_active_but_age_blocked")},
                     ensure_ascii=False, indent=1))
    print("works_active_but_age_blocked:", len(report["works_active_but_age_blocked"]))
    for x in report["works_active_but_age_blocked"][:10]:
        print("  WORK", x)


if __name__ == "__main__":
    main()
