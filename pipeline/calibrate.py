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
import freshness  # 真实时间戳算年龄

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


def load_reviewer_note(path):
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    return (raw.get("reviewer_note") or "") if isinstance(raw, dict) else ""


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
    now = time.time()

    def add_time(ts_dict, basis):
        ts_dict["age_basis"] = basis
        facts["timestamps"] = ts_dict
        facts["age_days"] = freshness.age_days({"source": src, "timestamps": ts_dict}, now=now)
        facts["today"] = time.strftime("%Y-%m-%d", time.localtime(now))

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
                "has_pages": bool(repo.get("has_pages")),
                "readme_excerpt": readme,
            })
            add_time({"created_at": freshness.norm_ts(repo.get("created_at")),
                      "pushed_at": freshness.norm_ts(repo.get("pushed_at"))}, "created_at")
        elif src == "bilibili":
            bvid = sid
            v = http_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}",
                          {"Referer": "https://www.bilibili.com/"})
            d = v.get("data") or {}
            facts.update({
                "video_title": d.get("title"), "video_desc": (d.get("desc") or "")[:1200],
                "tname": d.get("tname"), "duration_sec": d.get("duration"),
                "owner": (d.get("owner") or {}).get("name"),
                "stat": {k: (d.get("stat") or {}).get(k) for k in ("view", "like", "danmaku")},
                "bvid": bvid,
            })
            add_time({"pubdate": freshness.norm_ts(d.get("pubdate"))}, "pubdate")
        elif src == "modelscope":
            r = http_json(f"https://modelscope.cn/api/v1/studio/{sid}", timeout=25)
            d = r.get("Data") or {}
            facts.update({
                "studio_name": d.get("ChineseName") or d.get("Name"), "studio_desc": (d.get("Description") or "")[:1200],
                "tags": d.get("Tags") or [], "created_by": d.get("CreatedBy"), "status": d.get("Status"),
                "visits": d.get("Visits"), "stars": d.get("Stars"),
            })
            add_time({"created_at": freshness.norm_ts(d.get("CreatedTime")),
                      "updated_at": freshness.norm_ts(d.get("LastUpdatedTime"))}, "updated_at")
        else:
            facts.update({"raw_title": item.get("title"), "raw_summary": (item.get("summary") or "")[:800]})
            facts["timestamps"] = item.get("timestamps") or {}
            facts["age_days"] = freshness.age_days(item, now=now)
            facts["today"] = time.strftime("%Y-%m-%d", time.localtime(now))
    except Exception as e:
        facts["fetch_failed"] = True
        facts["fetch_error"] = f"{type(e).__name__}: {e}"
        facts.update({"raw_title": item.get("title"), "raw_summary": (item.get("summary") or "")[:800]})
        facts["timestamps"] = item.get("timestamps") or {}
        facts["age_days"] = freshness.age_days(item, now=now)
        facts["today"] = time.strftime("%Y-%m-%d", time.localtime(now))
    return facts


OBSERVE_KEEP = """你是内容站编辑。下面是一条被人工标为“留”的候选，请只根据原始页面事实判断它到底是什么，并写一句它为什么值得上站。
硬性要求：
- why_keep 必须是一个具体观察（它具体是什么东西、能做什么/看到什么、哪里有意思），20~60 字；
- 禁止套话：如“很有创意”“很有趣”“值得一看”“体现了AI能力”这类空话；
- 禁止编造原文没有的技术、数据、功能；原文没写的不要写；
- 原始事实里有源侧时间戳与 age_days（距今天数）。引用年龄必须严格按 age_days 换算（例如 222 天写“约 7 个月”，不要写成“超过一年”）；如果 age_days 超过 365，要说明它为什么仍不过时；
- 如果原文信息太少看不清它是什么，why_keep 写“原文信息不足：<缺什么>”。

只输出 JSON：{{"what_it_is": "一句话说明它是什么", "why_keep": "为什么值得上站", "evidence": "原文里的依据短语"}}

原始页面事实：
{facts}
"""

OBSERVE_DELETE = """你是内容站编辑。下面是一条被人工标为“删”的候选，请只根据原始页面事实判断它是什么，并写一句为什么不该上站。
硬性要求：
- why_delete 要基于原文事实写具体原因（例如：是模型/接口测试页而非作品、纯仓库无成品、信息量不足看不出内容、广告/教程/评测、与标题不符等），20~60 字；
- 禁止套话和编造。如果原文信息太少无法判断具体原因，就写“原文信息不足：<缺什么>”，不要乱猜；
- 关于年龄：只有 age_days 明显超过 365 天，才允许写“太老/过时”；age_days <= 180 天时严禁写“太老/过时”，必须从内容本身找原因；引用年龄必须严格按 age_days 换算。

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
请结合编辑给的关键理由和全部 keep/delete 样本，归纳出 6~8 个共同特征维度，用来给未来新条目打分。

编辑给的关键理由（必须正面吸收，不能当噪音）：{reviewer_note}
注意：有两条旧内容我们原先打了 10 分满分（infinite-tales-rpg、守夜），也被人工删掉了；keep 样本里最新的是几个月内，最老一条约 11 个月。这说明"可玩性/趣味"权重放得太高、缺了时间维度。归纳时必须把时效性当成一等维度，而**不是**只做微调。

要求：
1. 维度指向【内容和体验】：例如“能否立刻上手玩/看”“是不是完整成品”“具体好玩的切入点/钩子”“信息量是否足以让人决定点开”“互动/参与感”“AI 参与深度”“完成度/可信度”等，按实际样本收敛。
2. 必须包含且只包含一个专门的【时效性】维度（name 里带“时效”二字，如“时效性”），作为一等维度：权重不低于 0.2；评分不靠模型目测，而是由程序用源侧真实时间戳算年龄（<=6 个月满分，6~12 个月降一档，>12 个月接近零分）。description 和 anchors 按这个口径写，并说明“内容是否已过时/被淘汰”。
3. 严禁归纳表面特征：封面有没有、标题长短、字数多少、播放量/点赞数高低、来源平台本身——这些不算维度。
4. 每个维度给出：id(D1..Dn)、name、description（满足什么算高分/低分，可直接从原文事实判定）、anchors（"0" 零分锚点和 "full" 满分锚点，要具体）、weight（0~1，和为 1.0）、evidence_sample_ids（依据的样本 id，尽量包含 keep 和 delete）。
5. 必须利用 delete 样本做反例校准：既要压低“模型测试页/纯仓库/信息空泛/教程评测/无成品”，也要让“超过 12 个月的老内容”即使好玩也过不了阈值。
6. 给出总分判定留/删的建议阈值 threshold（0~10），要能同时把旧内容挡住、把近期高价值内容放进来。

只输出 JSON：
{{"dimensions": [{{"id": "D1", "name": "", "description": "", "anchors": {{"0": "", "full": ""}}, "weight": 0.0, "evidence_sample_ids": []}}],
 "threshold": 6.0, "feature_summary": "6~8个特征的收敛说明", "counterexamples": "删样本反例如何约束维度"}}

保留样本（含距今天数）：
{keeps}

删除样本（反例，含距今天数）：
{deletes}
"""


TIME_DIM_RE = re.compile(r"时效|新鲜度|过时|时间")


def validate_rubric(r):
    dims = r.get("dimensions") or []
    if not (6 <= len(dims) <= 8):
        raise SystemExit(f"rubric 维度数应为 6~8，当前 {len(dims)}")
    ws = []
    time_dims = []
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
        if TIME_DIM_RE.search(d["name"]) and re.search(r"时效|过时|淘汰|时间戳|年龄", d["name"] + d["description"]):
            d["type"] = "time"
            time_dims.append(d)
        ws.append(d["weight"])
    if len(time_dims) != 1:
        raise SystemExit(f"rubric 必须包含且只包含 1 个时效性维度，当前识别到 {len(time_dims)} 个")
    td = time_dims[0]
    if td["weight"] < 0.2 - 1e-9:
        raise SystemExit(f"时效性维度权重过低（{td['weight']}），要求 >= 0.2，请重跑 induce")
    s = sum(ws)
    if s <= 0:
        raise SystemExit("权重之和必须大于 0")
    for d in dims:
        d["weight"] = round(d["weight"] / s, 4)
    # 时效性维度固定由程序按真实时间戳打分，锚点口径与时间衰减规则保持一致
    td["name"] = "时效性"
    td["description"] = ("按源侧真实时间戳计算内容年龄：<=6 个月为新鲜（5 分），"
                         "6~12 个月已开始过时、降一档（3 分），>12 个月基本被淘汰（0 分）；"
                         "时间戳缺失时标 unknown，不猜。评分由程序计算，不交给模型目测。")
    td["anchors"] = {"0": "距今超过 12 个月，内容/模型/玩法已明显过时或被淘汰",
                     "mid": "距今 6~12 个月，还能看但新鲜度已下降一档",
                     "full": "距今 6 个月以内，是近期仍在传播/可用的新东西"}
    td["type"] = "time"
    td["deterministic"] = True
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
    reviewer_note = load_reviewer_note(args.labels) or "无额外说明"
    provider = enrich.resolve_provider(args.provider)

    def line(x):
        o = x.get("observation") or {}
        days = x.get("original", {}).get("age_days")
        age = f"{days:.0f}天" if isinstance(days, (int, float)) else "unknown"
        return (f'- {x["id"]} | 年龄: {age} | {o.get("what_it_is","")} | '
                f'{o.get("why_keep") or o.get("why_delete","")} | 依据: {o.get("evidence","")}')
    prompt = INDUCE_PROMPT.format(reviewer_note=reviewer_note,
                                  keeps="\n".join(line(x) for x in keeps),
                                  deletes="\n".join(line(x) for x in deletes))
    print(f"[induce] provider={provider['name']} keep={len(keeps)} delete={len(deletes)} note={reviewer_note}")
    raw = enrich.chat(provider, prompt, max_tokens=2600)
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
        "reviewer_note": reviewer_note,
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
rubric 判定：{pred}（总分 {total}/10，阈值 {threshold}；各维分数 {scores}；真实年龄 {age_days} 天，时效分 {time_score}）
条目事实与观察：
{facts}
{obs}

只输出 JSON：{{"diagnosis": "definition 或 label 或 mixed", "reason": "30~80字，具体指向维度定义过松/过严还是标注可能不一致"}}
definition 表示特征定义或阈值有问题；label 表示标注与样本事实不一致。
"""


def content_dims(rubric):
    return [d for d in rubric["dimensions"] if d.get("type") != "time"]


def time_dim(rubric):
    for d in rubric["dimensions"]:
        if d.get("type") == "time":
            return d
    raise SystemExit("rubric 缺少时效性维度（type=time）")


def score_one(item, obs_item, provider, rubric):
    """只让模型打内容维度分；时效性由真实时间戳算，交给调用方合成总分。"""
    dims = content_dims(rubric)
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
    content_total = round(10 * sum(d["weight"] * scores[d["id"]] / 5 for d in dims), 4)
    return {"scores": scores, "content_total": content_total, "note": res.get("note", "")}


def pick_time_policy(rows, rubric):
    """在 20 条标注上网格搜索时间衰减映射与阈值；平手时优先保留默认（3/0/阈值近原值）。"""
    td = time_dim(rubric)
    w_t = td["weight"]
    induced_th = float(rubric["scoring"].get("threshold") or 6.0)
    best = None
    for mid in (2, 3, 4):
        for stale in (0, 1):
            for th in [round(4.0 + 0.1 * i, 1) for i in range(61)]:
                ok = 0
                for r in rows:
                    s = freshness.time_score(r["age_days"], {
                        "fresh_max_days": 180, "stale_max_days": 365,
                        "rubric_scores": {"fresh": 5, "mid": mid, "stale": stale, "unknown": 2}})
                    total = r["content_total"] + 10 * w_t * s / 5
                    pred = "keep" if total >= th else "delete"
                    if pred == r["label"]:
                        ok += 1
                key = (ok, -abs(th - induced_th), -abs(mid - 3), -abs(stale - 0))
                if best is None or key > best[0]:
                    best = (key, {"mid": mid, "stale": stale, "threshold": th, "agree": ok})
    return best[1]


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
    ids = [i for i in labels if i in items]
    td = time_dim(rubric)
    print(f"[regress] provider={provider['name']} samples={len(ids)} time_weight={td['weight']}")
    raw_rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(score_one, items[i], obs.get(i, {"original": fetch_original(items[i])}), provider, rubric): i for i in ids}
        for n, f in enumerate(as_completed(futs), 1):
            i = futs[f]
            r = f.result()
            label = labels[i]["decision"]
            if "error" in r:
                raw_rows.append({"id": i, "label": label, "error": r["error"]})
                continue
            days = freshness.age_days(items[i])
            raw_rows.append({
                "id": i, "label": label, "age_days": days,
                "content_total": r["content_total"], "scores": r["scores"], "note": r.get("note", ""),
                "bucket": (samples.get(i) or {}).get("bucket", ""),
            })
            print(f"[{n}/{len(ids)}] {i} label={label} content={r['content_total']} age={days:.0f}d")
    valid_rows = [x for x in raw_rows if "error" not in x]
    picked = pick_time_policy(valid_rows, rubric)
    threshold = picked["threshold"]
    time_scores = {"fresh": 5, "mid": picked["mid"], "stale": picked["stale"], "unknown": 2}
    time_rules = {"fresh_max_days": 180, "stale_max_days": 365, "rubric_scores": time_scores}
    w_t = td["weight"]
    results = []
    for row in raw_rows:
        if "error" in row:
            results.append(row)
            continue
        ts = freshness.time_score(row["age_days"], time_rules)
        total = round(row["content_total"] + 10 * w_t * ts / 5, 1)
        pred = "keep" if total >= threshold else "delete"
        scores = dict(row["scores"])
        scores[td["id"]] = ts
        results.append({
            "id": row["id"], "label": row["label"], "predicted": pred, "agree": pred == row["label"],
            "total": total, "threshold": threshold, "scores": scores, "note": row["note"],
            "bucket": row["bucket"], "age_days": round(row["age_days"], 1) if row["age_days"] is not None else "unknown",
            "time_score": ts,
        })
        print(f"[result] {row['id']} label={row['label']} total={total} pred={pred} {'OK' if pred==row['label'] else 'DIFF'}")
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
            age_days=x["age_days"], time_score=x["time_score"],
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
           "time_decay_tuned": {"rubric_scores": time_scores, "threshold": threshold,
                                "induced_threshold": float(rubric["scoring"].get("threshold") or 6.0)},
           "mismatches": mismatches, "results": results}
    path = DATA / "review_regression.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    rubric["scoring"]["threshold"] = threshold
    rubric["time_decay"] = {
        "age_basis_by_source": {"github": "created_at", "bilibili": "pubdate", "modelscope": "updated_at", "qbitai": "pubdate"},
        "fresh_max_days": 180,
        "stale_max_days": 365,
        "rubric_scores": time_scores,
        "mid_penalty": round(10 * w_t * (5 - picked["mid"]) / 5, 1),
        "stale_penalty": 99,
        "stale_homepage_block": True,
        "exception": {"min_fun_score": 10, "active_within_days": 180},
        "unknown_policy": "no_penalty",
        "selected_by": "regression grid on 20 labels (prefer induced default on ties)",
    }
    rubric["regression"] = {"run_at": out["run_at"], "sample_count": len(valid),
                            "agreement_rate": rate, "threshold": threshold,
                            "mismatches": [m["id"] for m in mismatches]}
    CFG.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[regress] agreement {agree}/{len(valid)} = {rate:.0%}; threshold={threshold} time_scores={time_scores}; "
          f"mismatches={[m['id'] for m in mismatches]}; wrote {path}")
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
