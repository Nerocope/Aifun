"""LLM 结构化处理：每条内容一次调用，输出相关性、AI 证据、中文标题/简介、分类、趣味评分。"""
import json, os, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CFG = json.loads((ROOT / "config" / "llm.json").read_text(encoding="utf-8"))

# 主分类唯一：先分「AI 生成的作品」与「用 AI 的工具」两组，再在组内唯一归类
WORK_CATS = ["游戏", "视频", "图像艺术", "音乐", "实验"]
TOOL_CATS = ["开发工具", "内容创作工具", "生产力工具"]
CATEGORIES = WORK_CATS + TOOL_CATS + ["其他"]

CAT_GUIDE = """作品组（AI 生成/制作出来的成品本身）：
- 游戏：由 AI 制作、玩法完整、可直接玩的游戏或互动作品
- 视频：AI 生成的视频、动画、短片、影视内容
- 图像艺术：AI 生成的图像、绘画、设计、艺术字、3D 视觉等视觉作品
- 音乐：AI 生成或制作的音乐、歌曲、配音成品（语音克隆/合成工具不算，归内容创作工具）
- 实验：AI 做的趣味实验、玩具式互动网页、一次性整活 demo、随机生成器、测试小游戏、视觉特效玩具、沙盒实验，没有明确实用定位或玩法不完整的，都归这一类而不是游戏或工具
工具组（给人用 AI 的软件/应用/平台）：
- 开发工具：编程、代码生成、Agent、框架、开发运维类
- 内容创作工具：能稳定产出或编辑图像/视频/音频/文字/设计的工具、提示词工作台
- 生产力工具：办公、效率、搜索、数据、学习等
- 其他：确实无法归入以上

归类时先判断：能稳定产出内容给人用 → 工具组；本身是成品/游玩对象 → 作品组。作品组里玩法完整 → 游戏，只是好玩的小玩具/整活/实验演示 → 实验。
主分类只能选一个；tags 里可放多个短标签（如 "AI编写代码"、"开源"、"在线体验"、"可玩"），最多 5 个。"""

# 按来源追加判定规则
SOURCE_RULES = {
    "modelscope": """
补充规则（来源是魔搭创空间，可直接在线体验的 AI 应用/Demo）：
- 只要标题或简介能看出这是一个提供某种 AI 能力的应用/工具（如文生图、视频生成、语音克隆、3D 生成、写作等），就判 relevant=true；
- 只有标题、简介为空且从名字也看不出具体功能的，判 false；纯广告、引流、无关内容判 false；
- ai_attributes 写它提供的 AI 能力，如 ["文生图","图像编辑"]；ai_evidence 摘录简介原文，没简介时摘录标题；
- 分类：图像/绘画/取字/图像编辑类应用归「内容创作工具」，纯生成展示或视觉成品归「图像艺术」；视频类生成工具归「内容创作工具」，生成成品展示归「视频」；语音克隆/合成工具归「内容创作工具」，音乐成品归「音乐」；玩具式、趣味互动、游戏化网页 demo 优先归「实验」或「游戏」；编程/Agent 类归「开发工具」。
""",
    "bilibili": """
补充规则（来源是 B 站 UP 主投稿）：
- 只收 AI 生成或 AI 驱动的动画、短片、MV、电影片段、AI 制作游戏算 true；
- 教程、教学、测评、盘点、模型对比、行业解读、新闻资讯、产品广告、reaction、直播切片一律 false；
- 视频类作品归「视频」，纯 AI 游戏制作展示归「游戏」；
- 标题和简介禁止出现"B站""点击即玩""在线体验""更新""展示""体验"这类平台前缀和新闻腔，直接写作品本身。
""",
}


SECRETS_FILE = ROOT / "config" / "local_secrets.json"


def secret(name):
    """优先读环境变量，读不到再读本地忽略的 config/local_secrets.json。"""
    v = os.environ.get(name, "")
    if v:
        return v
    if SECRETS_FILE.exists():
        try:
            return str(json.loads(SECRETS_FILE.read_text(encoding="utf-8")).get(name) or "")
        except Exception:
            return ""
    return ""


def resolve_provider(name=None):
    name = name or os.environ.get("AIQ_PROVIDER") or CFG["default"]
    p = dict(CFG["providers"][name])
    p["name"] = name
    p["api_key"] = secret(p["api_key_env"])
    if not p["api_key"]:
        raise RuntimeError(f"缺少密钥 {p['api_key_env']}（环境变量或 config/local_secrets.json）")
    return p

PROMPT = """你是"AI 奇趣"内容站的编辑。判断下面这条内容是否值得收录。
收录标准：作品本身（游戏、视频、动画、程序、工具成品、实验、音乐/图像作品）必须由 AI 生成、AI 制作或 AI 直接编写，且标题/简介里有明确说法；魔搭创空间这类可直接体验的 AI 应用按下方补充规则判定。

判为 relevant=false 的情况：
1. 教程、课程、合集、保姆级教学、训练营、引流广告、软件安装包分享
2. 新闻、评测、行业观察、模型发布、公司动态
3. 供人使用 AI 的工具/平台/框架/Agent/提示词库（如用 Claude Code 做游戏的工具、AI 助手、AI 编程框架）——它们是给人用的工具，不是 AI 做出来的作品
4. 原文只说"使用 AI 开发"而没有说作品由 AI 生成/创作的，也判 false
5. 原文没明确提 AI 的，一律 false

参考例子：
- 标题《狂烧30亿token，我用ai做出了我梦寐以求的像素肉鸽游戏》，简介"用 GPT 做了一款游戏" → relevant=true，ai_evidence="我用ai做出了…像素肉鸽游戏"，category=游戏
- 标题"anyscene"，简介"Photoreal Blender scenes from a one-paragraph brief, built by AI" → relevant=true，ai_evidence="built by AI"，category=内容创作工具
- 标题"opengame"，简介"The Super Game Agent — ship your first $100K game with AI. Unity" → relevant=false，这是 AI 做游戏的工具平台，不是 AI 做出的作品
- 标题"warriorjs"，简介"An exciting game of programming and Artificial Intelligence" → relevant=false，这是用来学编程的游戏，原文没说由 AI 制作
- 标题"【全36集】即梦AI视频创作教程！" → relevant=false，教程

ai_evidence 只能摘抄或贴近转述原文里明确支持"作品由 AI 制作"的词句，严禁自行推断（原文没提 AI 就不要写"由AI编写代码"）；没有就写 "未知"。
summary_zh 只写原文有的信息，原文没写的细节写"未知"，禁止编造技术细节、数据、效果。
title_zh 要像人写的标题，不要生硬直译；summary_zh 要口语自然。

分类口径：
{cat_guide}

严格输出 JSON 对象，字段如下：
- relevant: 布尔值
- ai_attributes: 字符串数组，如 ["AI生成画面","AI编写代码"]（无法判断则空数组）
- ai_evidence: 字符串，原文证据，简短；没有则 "未知"
- title_zh: 字符串，自然的中文标题（原文为中文则精简保留原标题）
- summary_zh: 字符串，50~90 字自然中文简介，说明它是什么、由 AI 做了什么、有趣在哪，仅基于原文
- category: 只能从 {cats} 中选一个作为主分类
- tags: 字符串数组，0~5 个短标签
- fun_score: 1~10 的整数，趣味/新奇程度

内容信息：
{source_rule}
来源: {source}
标题: {title}
作者: {author}
简介: {summary}
补充: {extra}
统计: {stats}
"""


def category_group(cat):
    if cat in WORK_CATS:
        return "作品"
    if cat in TOOL_CATS:
        return "工具"
    return "其他"


def chat(provider, user, max_tokens=700):
    payload = {
        "model": provider["model"], "temperature": 0.4, "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": user}],
    }
    if provider.get("json_mode"):
        payload["response_format"] = {"type": "json_object"}
    if provider.get("thinking") is not None:
        payload["thinking"] = provider["thinking"]
    req = urllib.request.Request(provider["endpoint"], data=json.dumps(payload).encode("utf-8"), headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {provider['api_key']}",
    })
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode("utf-8"))
    text = data["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


def call_llm(item, provider=None):
    provider = provider or resolve_provider()
    user = PROMPT.format(
        cats="/".join(CATEGORIES), cat_guide=CAT_GUIDE, source=item["source"], title=item["title"],
        author=item.get("author", ""), summary=item.get("summary", "")[:350],
        extra=json.dumps(item.get("extra", {}), ensure_ascii=False)[:250],
        stats=json.dumps(item.get("stats", {}), ensure_ascii=False),
        source_rule=SOURCE_RULES.get(item["source"], ""),
    )
    res = chat(provider, user)
    res["relevant"] = bool(res.get("relevant"))
    res["fun_score"] = max(1, min(10, int(res.get("fun_score") or 5)))
    if res.get("category") not in CATEGORIES:
        res["category"] = "其他"
    res["category_group"] = category_group(res["category"])
    res["tags"] = [str(x) for x in (res.get("tags") or [])][:5]
    res["ai_attributes"] = [str(x) for x in (res.get("ai_attributes") or [])][:4]
    res["ai_evidence"] = str(res.get("ai_evidence") or "未知")
    res["_model"] = provider["model"]
    return res


RECLASS_PROMPT = """你是"AI 奇趣"内容站的分类编辑。根据已有中文条目信息，给出唯一主分类和 0~5 个短标签。
可选主分类只有这些词：游戏、视频、图像艺术、音乐、实验、开发工具、内容创作工具、生产力工具、其他。
注意：category 必须填上面某个具体分类词，不要填"作品组/工具组/作品/工具"。
{cat_guide}

严格输出 JSON：{{"category": "具体分类词", "tags": ["标签1", "标签2"]}}

条目：
来源: {source}
标题: {title_zh}
简介: {summary_zh}
AI 属性: {attrs}
原文证据: {evidence}
"""


def reclassify_one(item, provider):
    l = item["llm"]
    user = RECLASS_PROMPT.format(
        cat_guide=CAT_GUIDE, source=item["source"], title_zh=l.get("title_zh", ""),
        summary_zh=l.get("summary_zh", ""), attrs="、".join(l.get("ai_attributes") or []),
        evidence=l.get("ai_evidence", ""),
    )
    res = chat(provider, user, max_tokens=200)
    cat = res.get("category") if res.get("category") in CATEGORIES else "其他"
    return {"category": cat, "category_group": category_group(cat),
            "tags": [str(x) for x in (res.get("tags") or [])][:5]}


def reclassify(force_all=False):
    provider = resolve_provider(sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--reclassify" else None)
    path = DATA / "items.json"
    items = json.loads(path.read_text(encoding="utf-8"))
    if force_all:
        todo = [i for i in items if i.get("llm", {}).get("relevant")]
    else:
        todo = [i for i in items if i.get("llm", {}).get("relevant") and
                (i["llm"].get("category") not in CATEGORIES or i["llm"].get("category") == "其他"
                 or "tags" not in i["llm"] or "category_group" not in i["llm"])]
    print(f"reclassify provider={provider['name']} todo={len(todo)}")
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(reclassify_one, i, provider): i for i in todo}
        for n, f in enumerate(as_completed(futs), 1):
            it = futs[f]
            try:
                r = f.result()
                it["llm"].update(r)
                print(f"[{n}/{len(todo)}] {it['llm']['title_zh'][:24]} -> {r['category']} {r['tags']}")
            except Exception as e:
                print(f"[{n}/{len(todo)}] {it['id']} 失败 {type(e).__name__}: {e}")
    path.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    ok = [i for i in items if i.get("llm", {}).get("relevant")]
    print("category:", dict(Counter(i["llm"].get("category") for i in ok)))


def enrich_one(item, retries=2, provider=None):
    err = None
    for _ in range(retries + 1):
        try:
            return call_llm(item, provider)
        except Exception as e:
            err = e
            time.sleep(2)
    return {"relevant": None, "error": f"{type(e).__name__}: {err}"}


def main():
    provider = resolve_provider(sys.argv[1] if len(sys.argv) > 1 else None)
    print(f"provider={provider['name']} model={provider['model']}")
    raw = json.loads((DATA / "raw.json").read_text(encoding="utf-8"))
    out_path = DATA / "items.json"
    done, old_meta, old_items = {}, {}, {}
    if out_path.exists():
        for it in json.loads(out_path.read_text(encoding="utf-8")):
            if it.get("llm", {}).get("relevant") is not None:
                done[it["id"]] = it["llm"]
            old_meta[it["id"]] = {"status": it.get("status", "pending_review"),
                                  "drop_reason": it.get("drop_reason", "")}
            old_items[it["id"]] = it
    pending = [r for r in raw if r["id"] not in done]
    print(f"raw={len(raw)} cached={len(done)} pending={len(pending)}")
    results = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(enrich_one, r, 2, provider): r for r in pending}
        for i, f in enumerate(as_completed(futs), 1):
            r = futs[f]
            results[r["id"]] = f.result()
            print(f"[{i}/{len(pending)}] {r['title'][:32]} -> {results[r['id']].get('relevant')} {results[r['id']].get('error','')}", flush=True)
    items = []
    seen = set()
    for r in raw:
        llm = results.get(r["id"]) or done.get(r["id"])
        old = old_items.get(r["id"], {})
        item = dict(r)
        for k in ("cover", "liveness", "timestamps"):
            if not item.get(k) and old.get(k):
                item[k] = old[k]
        item["llm"] = llm
        meta = old_meta.get(r["id"], {})
        item["status"] = meta.get("status", "pending_review")
        if meta.get("drop_reason"):
            item["drop_reason"] = meta["drop_reason"]
        items.append(item)
        seen.add(r["id"])
    # raw 缺失但 items.json 已有的历史条目不能因为重建而丢失
    for old_id, old in old_items.items():
        if old_id not in seen and old.get("llm", {}).get("relevant") is not None:
            items.append(old)
    out_path.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = [i for i in items if i["llm"].get("relevant")]
    bad = [i for i in items if i["llm"].get("relevant") is False]
    err = [i for i in items if i["llm"].get("relevant") is None]
    by_src = {}
    for i in ok:
        by_src[i["source"]] = by_src.get(i["source"], 0) + 1
    print(f"relevant={len(ok)} irrelevant={len(bad)} failed={len(err)} by_source={by_src}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--reclassify":
        reclassify()
    elif len(sys.argv) > 1 and sys.argv[1] == "--reclassify-all":
        reclassify(force_all=True)
    else:
        main()
