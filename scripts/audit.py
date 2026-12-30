# -*- coding: utf-8 -*-
"""自检脚本：凑数 / 重复 / 分类抽查 / 死链 / 抽样原文核对材料。结果写入 data/audit_report.json"""
import json, os, random, re, sys, time, urllib.request, urllib.error
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ITEMS = json.load(open(os.path.join(ROOT, "data", "items.json"), encoding="utf-8"))
PUB = [i for i in ITEMS if i.get("llm", {}).get("relevant") and i.get("status") != "rejected"]
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


def get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def cmd_shorts():
    short = [(i["id"], i["source"], i["llm"].get("title_zh"), i["llm"].get("summary_zh"), len(i["llm"].get("summary_zh") or ""))
             for i in PUB if len(i["llm"].get("summary_zh") or "") < 30]
    nocover = [(i["id"], i["source"], i["llm"].get("title_zh")) for i in PUB if not i.get("cover")]
    notags = [(i["id"], i["source"], i["llm"].get("title_zh")) for i in PUB if not (i["llm"].get("tags") or [])]
    r = {"short_summary": short, "no_cover": nocover, "no_tags": notags}
    print("short(<30):", len(short), "| no_cover:", len(nocover), "| no_tags:", len(notags))
    print("short by source:", Counter(x[1] for x in short))
    for x in short[:20]:
        print("  SHORT", x[1], x[2][:26], "|", (x[3] or "")[:52], "| len", x[4])
    print("nocover by source:", Counter(x[1] for x in nocover))
    for x in nocover[:10]:
        print("  NOCOVER", x[1], x[2][:30])
    for x in notags[:5]:
        print("  NOTAGS", x[1], x[2][:30])
    return r


def norm_title(t):
    t = (t or "").lower()
    t = re.sub(r"[（(].*?[）)]", "", t)
    t = re.sub(r"[\s\-_·:：/]+", "", t)
    return t


FAMILY_RULES = [
    ("语音克隆/TTS", r"语音|克隆|tts|sovits|cosyvoice|index-tts|omnivoice|chattts|voice|配音|音色|speech|asr|识别|字幕|音频|歌曲|音乐|music|singer"),
    ("文生图/图像编辑", r"文生图|图像|图片|绘画|生图|flux|sana|qwen-image|anima|krea|image|3d|tripo|图生|修复|超分"),
    ("视频生成", r"视频|动画|animate|h3|wan|video|animate|seedance|sora|片"),
    ("游戏/互动作品", r"游戏|可玩|幸存者|肉鸽|rpg|pvp|植物大战|jojo"),
]


def family_of(it):
    l = it["llm"]
    text = ((l.get("title_zh") or "") + " " + (l.get("summary_zh") or "") + " " + " ".join(l.get("tags") or [])).lower()
    for name, pat in FAMILY_RULES:
        if re.search(pat, text):
            return name
    return "其他"


def cmd_dups():
    ms = [i for i in PUB if i["source"] == "modelscope"]
    fam = Counter(family_of(i) for i in ms)
    print("modelscope total:", len(ms), "families:", dict(fam))
    for k, v in fam.most_common():
        print(f"  {k}: {v} ({v/len(ms)*100:.0f}%)")
    groups = defaultdict(list)
    for i in ms:
        groups[norm_title(i["llm"].get("title_zh"))].append(i)
    dups = {k: [(x["id"], x["llm"]["title_zh"], x.get("stats", {}).get("visits"), x["llm"]["fun_score"]) for x in v]
            for k, v in groups.items() if len(v) > 1}
    print("exact/near dup groups:", len(dups))
    for k, v in dups.items():
        print("  DUP", k[:28], "->", len(v), [x[1][:24] for x in v])
    # 宽松：去掉版本号/通用词后相同
    def loose(t):
        t = norm_title(t)
        t = re.sub(r"v?\d+(\.\d+)*|0\.5b|2\.5|1\.5|2\.0|模型|演示|在线体验|官方|测试|demo|空间|应用|工具|生成器|生成|工作台|平台|-", "", t)
        return t
    lg = defaultdict(list)
    for i in ms:
        lg[loose(i["llm"].get("title_zh"))].append(i)
    ldups = {k: [(x["id"], x["llm"]["title_zh"], x.get("stats", {}).get("visits")) for x in v] for k, v in lg.items() if len(v) > 1 and k}
    print("loose dup groups:", len(ldups))
    for k, v in ldups.items():
        print("  LDUP", k[:20], "->", [(x[1][:26], x[2]) for x in v])
    return {"families": dict(fam), "exact_dups": dups, "loose_dups": ldups}


def cmd_cats():
    bycat = defaultdict(list)
    for i in PUB:
        bycat[i["llm"].get("category")].append(i)
    rng = random.Random(42)
    for cat, arr in sorted(bycat.items()):
        print(f"=== {cat} ({len(arr)})")
        for i in rng.sample(arr, min(5, len(arr))):
            print("  -", i["source"], "|", i["llm"]["title_zh"][:34], "|", (i["llm"]["summary_zh"] or "")[:70])
    print("=== 其他 全部")
    for i in bycat.get("其他", []):
        print("  ID", i["id"], "|", i["title"], "|", i["llm"]["summary_zh"], "|", i.get("url"))


def check_link(i):
    src = i["source"]
    try:
        if src == "github":
            tok = os.environ.get("GH_TOKEN", "")
            st, _ = get(f"https://api.github.com/repos/{i['source_id']}",
                        {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"})
            return i["id"], st, "" if st == 200 else ("not_found" if st == 404 else f"http_{st}")
        if src == "bilibili":
            time.sleep(0.4)
            st, body = get(f"https://api.bilibili.com/x/web-interface/view?bvid={i['source_id']}",
                           {"Referer": "https://www.bilibili.com/"})
            if st == 200:
                d = json.loads(body)
                if d.get("code") == 0:
                    return i["id"], 200, ""
                return i["id"], d.get("code"), d.get("message", "api_error")
            return i["id"], st, f"http_{st}"
        if src == "modelscope":
            st, body = get(f"https://modelscope.cn/api/v1/studio/{i['source_id']}", timeout=20)
            if st == 200:
                d = json.loads(body).get("Data") or {}
                if not d:
                    return i["id"], 404, "data_null"
                if d.get("NeedLogin"):
                    return i["id"], 200, "need_login"
                if d.get("Status") not in ("Running", "Deployed"):
                    return i["id"], 200, f"status_{d.get('Status')}"
                return i["id"], 200, ""
            return i["id"], st, f"http_{st}"
        return i["id"], None, "unknown_source"
    except Exception as e:
        return i["id"], None, f"{type(e).__name__}: {e}"


def cmd_links():
    bad = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for id_, st, note in ex.map(check_link, PUB):
            if st != 200 or note:
                bad.append((id_, st, note))
    print("checked:", len(PUB), "bad:", len(bad))
    for b in bad:
        print("  BAD", b)
    return bad


def cmd_sample():
    rng = random.Random(20261231)
    sample = rng.sample(PUB, 12)
    out = []
    for i in sample:
        src = i["source"]
        orig = ""
        if src == "github":
            st, desc = get(f"https://api.github.com/repos/{i['source_id']}", {"Authorization": f"Bearer {os.environ.get('GH_TOKEN','')}", "Accept": "application/vnd.github+json"})
            d = json.loads(desc or "{}")
            orig = f"desc: {d.get('description')} | topics: {d.get('topics')} | stars: {d.get('stargazers_count')} | lang: {d.get('language')}"
            st, rd = get(f"https://api.github.com/repos/{i['source_id']}/readme", {"Authorization": f"Bearer {os.environ.get('GH_TOKEN','')}", "Accept": "application/vnd.github.raw"})
        elif src == "bilibili":
            time.sleep(0.5)
            st, body = get(f"https://api.bilibili.com/x/web-interface/view?bvid={i['source_id']}", {"Referer": "https://www.bilibili.com/"})
            d = (json.loads(body or "{}").get("data") or {})
            orig = f"title: {d.get('title')} | owner: {(d.get('owner') or {}).get('name')} | desc: {(d.get('desc') or '')[:500]}"
        else:
            st, body = get(f"https://modelscope.cn/api/v1/studio/{i['source_id']}")
            d = (json.loads(body or "{}").get("Data") or {})
            orig = f"ChineseName: {d.get('ChineseName')} | Desc: {d.get('Description')} | ReadMe: {re.sub(r'<[^>]+>|#|\\s+', ' ', (d.get('ReadMeContent') or ''))[:400]}"
        out.append({"id": i["id"], "source": src, "summary_zh": i["llm"]["summary_zh"], "attrs": i["llm"].get("ai_attributes"),
                    "evidence": i["llm"].get("ai_evidence"), "raw_title": i["title"], "raw_summary": (i.get("summary") or "")[:300],
                    "original_excerpt": (orig or (rd if src == "github" else ""))[:900]})
    json.dump(out, open(os.path.join(ROOT, "data", "audit_sample.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for n, x in enumerate(out, 1):
        print(f"### {n} {x['id']}")
        print("  中文:", x["summary_zh"])
        print("  属性:", x["attrs"], "| 证据:", x["evidence"])
        print("  原文:", x["original_excerpt"][:420].replace("\n", " "))


if __name__ == "__main__":
    cmd = sys.argv[1]
    r = None
    if cmd == "shorts":
        r = cmd_shorts()
    elif cmd == "dups":
        r = cmd_dups()
    elif cmd == "cats":
        cmd_cats()
    elif cmd == "links":
        r = cmd_links()
    elif cmd == "sample":
        cmd_sample()
    if r is not None:
        path = os.path.join(ROOT, "data", "audit_report.json")
        old = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
        old[cmd] = r
        json.dump(old, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
