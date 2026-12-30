# -*- coding: utf-8 -*-
"""人工校准闭环：读原文写理由 → 归纳 rubric → 回归验证。

用法（等 data/labels.json 回来后直接运行）：
  python pipeline/calibrate.py observe   # 第1~2步：抓原始页面 + LLM 写具体理由 -> data/review_observed.json
  python pipeline/calibrate.py induce    # 第3~5步：归纳 6~8 个维度、锚点、权重 -> config/review_rules.json
  python pipeline/calibrate.py regress   # 第6步：用 rubric 回测 20 条 -> data/review_regression.json
  python pipeline/calibrate.py all
"""
import argparse, json, os, re, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import enrich  # 复用 resolve_provider / chat

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CFG = ROOT / "config" / "review_rules.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
SURFACE_WORDS = re.compile(r"封面|标题长短|标题长度|字数|简介长度|是否有图|图片数量|播放量|点赞数|粉丝数")


# ---------------- 通用读写 ----------------
def load_labels(path):
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"缺少标注文件 {p}。请先在审阅页点完 20 条并导出 labels.json 放到该路径。")
    raw = json.loads(p.read_text(encoding="utf-8"))
    arr = raw.get("labels") if isinstance(raw, dict) else raw
    out = {}
    for x in arr or []:
        if x.get("id") and x.get("decision") in ("keep", "delete"):
            out[x["id"]] = {"decision": x["decision"], "time": x.get("time", "")}
    if not out:
        raise SystemExit(f"{p} 里没有有效的 id/decision 记录（decision 只能是 keep 或 delete）。")
    return out


def load_items(path):
    return {i["id"]: i for i in json.loads(Path(path).read_text(encoding="utf-8"))}


def load_samples(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {s["id"]: s for s in raw.get("samples", [])}


def http_get(url, headers=None, timeout=20, retries=1):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(1.5 * (i + 1))
    raise last


def http_json(url, headers=None, timeout=20, retries=1):
    return json.loads(http_get(url, headers, timeout, retries))


# ---------------- 第1步：读原文 ----------------
def fetch_original(item):
    """按来源读取原始页面事实，失败时明确标记 fetch_failed，不拿中文简介冒充原文。"""
    src, sid = item["source"], item["source_id"]
    facts = {"source": src, "source_id": sid, "url": item.get("url", "")}
    try:
        if src == "github":
            token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
            hdr = {"Accept": "application/vnd.github+json"}
            if token:
                hdr["Authorization"] = f"Bearer {token}"
            repo = http_json(f"https://api.github.com/repos/{sid}", hdr)
            readme = ""
            try:
                rh = dict(hdr)
                rh["Accept"] = "application/vnd.github.raw"
                readme = http_get(f"https://api.github.com/repos/{sid}/readme", rh, timeout=20)[:2200]
            except Exception as e:
                readme = f"(README 获取失败: {type(e).__name__})"
            facts.update({
                "name": repo.get("full_name"), "repo_description": repo.get("description") or "",
                "homepage": repo.get("homepage") or "", "topics": repo.get("topics") or [],
                "language": repo.get("language") or "", "stars": repo.get("stargazers_count"),
                "has_pages": bool(repo.get("has_pages")), "created_at": repo.get("created_at"),
                "readme_excerpt": readme,
            })
        elif src == "bilibili":
            bvid = sid
            v = http_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                          {"Referer": "https://www.bilibili.com/"})
            d = v.get("data") or {}
            facts.update({
                "video_title": d.get("title"), "video_desc": (d.get("desc") or "")[:1200],
                "tname": d.get("tname"), "duration_sec": d.get("duration"),
                "owner": (d.get("owner") or {}).get("name"), "pubdate": d.get("pubdate"),
                "stat": {k: (d.get("stat") or {}).get(k) for k in ("view", "like", "danmaku")},
                "bvid": bvid,
            })
        elif src == "modelscope":
            r = http_json(f"https://modelscope.cn/api/v1/studio/{sid}", timeout=25)
            d = r.get("Data") or {}
            facts.update({
                "studio_name": d.get("ChineseName") or d.get("Name"), "studio_desc": (d.get("Description") or "")[:1200],
                "tags": d.get("Tags") or [], "created_by": d.get("CreatedBy"), "status": d.get("Status"),
                "visits": d.get("Visits"), "stars": d.get("Stars"),
            })
        else:
            facts.update({"raw_title": item.get("title"), "raw_summary": (item.get("summary") or "")[:800]})
    except Exception as e:
        facts["fetch_failed"] = True
        facts["fetch_error"] = f"{type(e).__name__}: {e}"
        facts.update({"raw_title": item.get("title"), "raw_summary": (item.get("summary") or "")[:800]})
    return facts


OBSERVE_KEEP = """你是内容站编辑。下面是一条被人工标为“留”的候选，请只根据原始页面事实判断它到底是什么，并写一句它为什么值得上站。
硬性要求：
- why_keep 必须是一个具体观察（它具体是什么东西、能做什么/看到什么、哪里有意思），20~60 字；
- 禁止套话：如“很有创意”“很有趣”“值得一看”“体现了AI能力”这类空话；
- 禁止编造原文没有的技术、数据、功能；原文没写的不要写；
- 如果原文信息太少看不清它是什么，why_keep 写“原文信息不足：<缺什么>”。

只输出 JSON：{{"what_it_is": "一句话说明它是什么", "why_keep": "为什么值得上站", "evidence": "原文里的依据短语"}}

原始页面事实：
{facts}
"""

OBSERVE_DELETE = """你是内容站编辑。下面是一条被人工标为“删”的候选，请只根据原始页面事实判断它是什么，并写一句为什么不该上站。
硬性要求：
- why_delete 要具体（例如：是模型/接口测试页而非作品、纯源码仓库无成品、信息量不足看不出内容、广告/教程/评测等），20~60 字；
- 禁止套话和编造。

只输出 JSON：{{"what_it_is": "一句话说明它是什么", "why_delete": "为什么该删", "evidence": "原文里的依据短语"}}

原始页面事实：
{facts}
"""


def observe_one(item, dec, provider):
    facts = fetch_original(item)
    prompt = (OBSERVE_KEEP if dec == "keep" else OBSERVE_DELETE).format(
        facts=json.dumps(facts, ensure_ascii=False)[:4200])
    err, res = None, None
    for _ in range(3):
        try:
            res = enrich.chat(provider, prompt, max_tokens=500)
            break
        except Exception as e:
            err = e
            time.sleep(2)
    if res is None:
        res = {"error": f"{type(err).__name__}: {err}"}
    return facts, res


def cmd_observe(args):
    labels = load_labels(args.labels)
    items, samples = load_items(args.items), load_samples(args.sample)
    provider = enrich.resolve_provider(args.provider)
    ids = [i for i in labels if i in items]
    print(f"[observe] provider={provider['name']} model={provider['model']} labeled={len(ids)}")
    out = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(observe_one, items[i], labels[i]["decision"], provider): i for i in ids}
        for n, f in enumerate(as_completed(futs), 1):
            i = futs[f]
            facts, obs = f.result()
            out.append({
                "id": i, "decision": labels[i]["decision"], "label_time": labels[i]["time"],
                "bucket": (samples.get(i) or {}).get("bucket", ""),
                "fetch_failed": bool(facts.get("fetch_failed")), "fetch_error": facts.get("fetch_error", ""),
                "original": facts, "observation": obs,
            })
            print(f"[{n}/{len(ids)}] {i} keep={labels[i]['decision']=='keep'} -> {str(obs.get('why_keep') or obs.get('why_delete') or obs.get('error'))[:60]}")
    out.sort(key=lambda x: (x["decision"], x["id"]))
    path = DATA / "review_observed.json"
    path.write_text(json.dumps({"updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "model": provider["model"], "items": out}, ensure_ascii=False, indent=1), encoding="utf-8")
    failed = [x["id"] for x in out if x["fetch_failed"]]
    print(f"[observe] wrote {path} items={len(out)} fetch_failed={len(failed)} {failed}")
    return path


# ---------------- 第3~5步：归纳 rubric ----------------
INDUCE_PROMPT = """你是内容站主编。下面是 20 条人工标注样本：keep 是编辑审核后决定留下的，delete 是决定删掉的（含具体理由）。
请从这些都留下了的条目里，归纳出 6~8 个共同特征维度，用来给未来新条目打分。

要求：
1. 维度必须指向【内容和体验】：例如“能否立刻上手玩/看”“是不是一个完整成品”“具体好玩的切入点/钩子”“信息量是否足以让人决定点开”“互动/参与感”“AI 参与深度”“新鲜度/意外感”“完成度/可信度”等方向，自行按实际样本收敛，不要照抄。
2. 严禁归纳表面特征：封面有没有、标题长短、字数多少、播放量/点赞数高低、来源平台本身——这些不算可爱维度。
3. 每个维度给出：id(D1..Dn)、name、description（满足什么算高分/低分，可直接从原文事实判定）、anchors（"0" 零分锚点和 "full" 满分锚点，要具体）、weight（0~1，和必须为 1.0）、evidence_sample_ids（依据的样本 id，尽量包含 keep 和 delete）。
4. 必须利用 delete 样本做反例校准：说明这些维度如何把“模型测试页/纯仓库/信息空泛/教程评测/无成品”的条目压低分。
5. 给出总分判定留/删的建议阈值 threshold（0~10）。

只输出 JSON：
{{"dimensions": [{{"id": "D1", "name": "", "description": "", "anchors": {{"0": "", "full": ""}}, "weight": 0.0, "evidence_sample_ids": []}}],
 "threshold": 6.0, "feature_summary": "6~8个特征的收敛说明", "counterexamples": "删样本反例如何约束维度"}}

保留样本：
{keeps}

删除样本（反例）：
{deletes}
"""


def validate_rubric(r):
    dims = r.get("dimensions") or []
    if not (6 <= len(dims) <= 8):
        raise SystemExit(f"rubric 维度数应为 6~8，当前 {len(dims)}")
    ws = []
    for k, d in enumerate(dims, 1):
        d["id"] = f"D{k}"
        if not d.get("name") or not d.get("description"):
            raise SystemExit(f"{d['id']} 缺 name/description")
        if SURFACE_WORDS.search(json.dumps(d, ensure_ascii=False)):
            raise SystemExit(f"{d['id']} 含表面特征词（封面/标题/字数/播放量等），请重跑 induce 或人工改写")
        a = d.get("anchors") or {}
        if not a.get("0") or not a.get("full"):
            raise SystemExit(f"{d['id']} 缺零分或满分锚点")
        d["score_range"] = [0, 5]
        d["weight"] = float(d.get("weight") or 0)
        ws.append(d["weight"])
    s = sum(ws)
    if s <= 0:
        raise SystemExit("权重之和必须大于 0")
    for d in dims:
        d["weight"] = round(d["weight"] / s, 4)
    r["dimensions"] = dims
    r["threshold"] = float(r.get("threshold") or 6.0)
    return r


def cmd_induce(args):
    obs_path = DATA / "review_observed.json"
    if not obs_path.exists():
        raise SystemExit("缺少 data/review_observed.json，请先运行 observe。")
    obs = json.loads(obs_path.read_text(encoding="utf-8"))["items"]
    keeps = [x for x in obs if x["decision"] == "keep"]
    deletes = [x for x in obs if x["decision"] == "delete"]
    if not keeps or not deletes:
        raise SystemExit("标注样本需要同时包含 keep 和 delete 才能做反例校准。")
    labels = load_labels(args.labels)
    provider = enrich.resolve_provider(args.provider)

    def line(x):
        o = x.get("observation") or {}
        return f'- {x["id"]} | {o.get("what_it_is","")} | {o.get("why_keep") or o.get("why_delete","")} | 依据: {o.get("evidence","")}'
    prompt = INDUCE_PROMPT.format(keeps="\n".join(line(x) for x in keeps), deletes="\n".join(line(x) for x in deletes))
    print(f"[induce] provider={provider['name']} keep={len(keeps)} delete={len(deletes)}")
    raw = enrich.chat(provider, prompt, max_tokens=2200)
    r = validate_rubric(raw)
    base = json.loads(CFG.read_text(encoding="utf-8"))
    base.update({
        "version": 2, "kind": "rubric", "status": "ready",
        "induced_at": time.strftime("%Y-%m-%d %H:%M:%S"), "model": provider["model"],
        "dimensions": r["dimensions"],
    })
    base["scoring"]["threshold"] = r["threshold"]
    base["calibration"] = {
        "keep_ids": sorted(i for i, v in labels.items() if v["decision"] == "keep"),
        "delete_ids": sorted(i for i, v in labels.items() if v["decision"] == "delete"),
        "feature_summary": r.get("feature_summary", ""),
        "counterexamples": r.get("counterexamples", ""),
    }
    CFG.write_text(json.dumps(base, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[induce] wrote {CFG}: dims={len(r['dimensions'])} threshold={r['threshold']}")
    for d in r["dimensions"]:
        print(f"  {d['id']} {d['name']} w={d['weight']} | 0: {d['anchors']['0'][:26]} | full: {d['anchors']['full'][:26]}")
    return CFG


# ---------------- 第6步：回归验证 ----------------
SCORE_PROMPT = """你是内容站评审。请按下面的 rubric 给这一条候选逐维打 0~5 的整数分，只依据给出的原始事实与观察。
各维只能打整数 0~5；拿不准按偏保守打低分。只输出 JSON：{{"scores": {{{score_keys}}}, "note": "一句话打分依据"}}

{rubric}

条目信息：
{facts}
{obs}
"""

DIAG_PROMPT = """下面这条样本的 rubric 判定与人工标注不一致，请判断更可能是哪边的问题，并说明依据。
标注：{label}
rubric 判定：{pred}（总分 {total}/10，阈值 {threshold}；各维分数 {scores}）
条目事实与观察：
{facts}
{obs}

只输出 JSON：{{"diagnosis": "definition 或 label 或 mixed", "reason": "30~80字，具体指向维度定义过松/过严还是标注可能不一致"}}
definition 表示特征定义或阈值有问题；label 表示标注与样本事实不一致。
"""


def score_one(item, obs_item, provider, rubric):
    dims = rubric["dimensions"]
    keys = ", ".join(f'"{d["id"]}": 0' for d in dims)
    rubric_txt = "\n".join(
        f'- {d["id"]} {d["name"]}（权重{d["weight"]}）：{d["description"]} | 0分锚点：{d["anchors"]["0"]} | 满分锚点：{d["anchors"]["full"]}'
        for d in dims)
    prompt = SCORE_PROMPT.format(score_keys=keys, rubric=rubric_txt,
                                 facts=json.dumps(obs_item.get("original", {}), ensure_ascii=False)[:3600],
                                 obs=json.dumps(obs_item.get("observation", {}), ensure_ascii=False)[:900])
    err, res = None, None
    for _ in range(3):
        try:
            res = enrich.chat(provider, prompt, max_tokens=500)
            break
        except Exception as e:
            err = e
            time.sleep(2)
    if res is None:
        return {"error": f"{type(err).__name__}: {err}"}
    raw = res.get("scores") or {}
    scores = {}
    for d in dims:
        try:
            v = int(round(float(raw.get(d["id"], 0))))
        except Exception:
            v = 0
        scores[d["id"]] = max(0, min(5, v))
    total = round(10 * sum(d["weight"] * scores[d["id"]] / 5 for d in dims), 1)
    return {"scores": scores, "total": total, "note": res.get("note", "")}


def cmd_regress(args):
    rubric = json.loads(CFG.read_text(encoding="utf-8"))
    if not rubric.get("dimensions"):
        raise SystemExit("rubric 维度为空，请先运行 induce。")
    labels = load_labels(args.labels)
    items, samples = load_items(args.items), load_samples(args.sample)
    obs_path = DATA / "review_observed.json"
    if not obs_path.exists():
        raise SystemExit("缺少 data/review_observed.json，请先运行 observe。")
    obs = {x["id"]: x for x in json.loads(obs_path.read_text(encoding="utf-8"))["items"]}
    provider = enrich.resolve_provider(args.provider)
    threshold = float(rubric["scoring"].get("threshold") or 6.0)
    ids = [i for i in labels if i in items]
    print(f"[regress] provider={provider['name']} samples={len(ids)} threshold={threshold}")
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(score_one, items[i], obs.get(i, {"original": fetch_original(items[i])}), provider, rubric): i for i in ids}
        for n, f in enumerate(as_completed(futs), 1):
            i = futs[f]
            r = f.result()
            label = labels[i]["decision"]
            if "error" in r:
                results.append({"id": i, "label": label, "error": r["error"]})
                continue
            pred = "keep" if r["total"] >= threshold else "delete"
            results.append({
                "id": i, "label": label, "predicted": pred, "agree": pred == label,
                "total": r["total"], "threshold": threshold, "scores": r["scores"], "note": r.get("note", ""),
                "bucket": (samples.get(i) or {}).get("bucket", ""),
            })
            print(f"[{n}/{len(ids)}] {i} label={label} total={r['total']} pred={pred} {'OK' if pred==label else 'DIFF'}")
    valid = [x for x in results if "error" not in x]
    agree = sum(1 for x in valid if x["agree"])
    rate = round(agree / len(valid), 4) if valid else 0.0

    mismatches = []
    for x in valid:
        if x["agree"]:
            continue
        o = obs.get(x["id"], {})
        prompt = DIAG_PROMPT.format(
            label=x["label"], pred=x["predicted"], total=x["total"], threshold=threshold,
            scores=json.dumps(x["scores"], ensure_ascii=False),
            facts=json.dumps(o.get("original", {}), ensure_ascii=False)[:2600],
            obs=json.dumps(o.get("observation", {}), ensure_ascii=False)[:700])
        diag = {}
        for _ in range(2):
            try:
                diag = enrich.chat(provider, prompt, max_tokens=300)
                break
            except Exception as e:
                diag = {"diagnosis": "unknown", "reason": f"诊断调用失败 {type(e).__name__}"}
                time.sleep(2)
        m = dict(x)
        m["diagnosis"] = diag.get("diagnosis", "unknown")
        m["diagnosis_reason"] = diag.get("reason", "")
        mismatches.append(m)

    out = {"run_at": time.strftime("%Y-%m-%d %H:%M:%S"), "model": provider["model"],
           "sample_count": len(valid), "agreement_rate": rate, "threshold": threshold,
           "mismatches": mismatches, "results": results}
    path = DATA / "review_regression.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    rubric["regression"] = {"run_at": out["run_at"], "sample_count": len(valid),
                            "agreement_rate": rate, "mismatches": [m["id"] for m in mismatches]}
    CFG.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[regress] agreement {agree}/{len(valid)} = {rate:.0%}; mismatches={[m['id'] for m in mismatches]}; wrote {path}")
    return path


def main():
    ap = argparse.ArgumentParser(description="人工校准闭环：读原文写理由 → 归纳 rubric → 回归验证")
    ap.add_argument("cmd", choices=["observe", "induce", "regress", "all"])
    ap.add_argument("--labels", default=str(DATA / "labels.json"))
    ap.add_argument("--sample", default=str(DATA / "review_sample.json"))
    ap.add_argument("--items", default=str(DATA / "items.json"))
    ap.add_argument("--provider", default=None, help="覆盖 config/llm.json 的默认模型")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    if args.cmd in ("observe", "all"):
        cmd_observe(args)
    if args.cmd in ("induce", "all"):
        cmd_induce(args)
    if args.cmd in ("regress", "all"):
        cmd_regress(args)


if __name__ == "__main__":
    main()
