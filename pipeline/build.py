"""静态站点构建：纯 HTML + CSS，无 JS 依赖，file:// 与部署后一致。
site/ 仅 5 个文件：index.html（作品首页）、tools.html（工具库）、details.html（全部详情，hash 定位）、style.css、items.json。
卡片与导航都是真实 <a href>；筛选为纯 CSS radio；详情用 :target，刷新/直链不 404。"""
import html, json, re, shutil, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SITE = ROOT / "site"

SOURCE_LABEL = {"github": "GitHub", "bilibili": "B站", "qbitai": "量子位", "modelscope": "魔搭创空间"}
WORK_ORDER = ["视频", "游戏", "图像艺术", "艺术", "音乐", "实验"]
TOOL_ORDER = ["内容创作工具", "开发工具", "生产力工具", "工具", "程序"]
SLUG = {"视频": "video", "游戏": "game", "图像艺术": "imageart", "艺术": "art", "音乐": "music",
        "实验": "experiment", "内容创作工具": "content", "开发工具": "dev", "生产力工具": "productivity",
        "工具": "tool", "程序": "program", "其他": "other"}
ICON_ALIAS = {"music": "art", "imageart": "art", "content": "tool", "dev": "program", "productivity": "tool"}


def slug_of(cat):
    return SLUG.get(cat, "other")


def ordered_cats(present, order):
    """按偏好顺序排列实际出现的分类，未知分类补在末尾，避免筛选栏漏项。"""
    return [c for c in order if c in present] + sorted(c for c in present if c not in order)

ICONS = {
    "game": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="7" width="19" height="10" rx="4"/><path d="M7 10v4M5 12h4"/><circle cx="15.5" cy="11" r=".8"/><circle cx="18" cy="13.5" r=".8"/></svg>',
    "video": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="5" width="19" height="14" rx="3"/><path d="M10 9.5l5 2.5-5 2.5z"/></svg>',
    "art": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="M4 17l5-5 4 4 3-3 4 4"/></svg>',
    "experiment": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M9 3h6M10 3v6l-5 9a2 2 0 001.8 3h10.4A2 2 0 0019 18l-5-9V3"/><path d="M7.5 15h9"/></svg>',
    "tool": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14.7 6.3a4 4 0 00-5.4 5.4L4 17l3 3 5.3-5.3a4 4 0 005.4-5.4l-2.6 2.6-2-2z"/></svg>',
    "program": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M8 8l-5 4 5 4M16 8l5 4-5 4M14 5l-4 14"/></svg>',
    "other": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l2.2 5.2L20 9l-4 4 1 6-5-2.8L7 19l1-6-4-4 5.8-.8z"/></svg>',
}

CSS = """
:root{--bg:#0c0d12;--card:#16171f;--card2:#1c1e28;--line:#272936;--tx:#e8e9f0;--dim:#9a9cae;--acc:#7c5cff;--acc2:#22d3a6;--warn:#f5a623}
*{box-sizing:border-box}
html,body{margin:0;max-width:100%;overflow-x:hidden}
body{background:var(--bg);color:var(--tx);font:15px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
a{color:inherit;text-decoration:none}
.wrap{max-width:1120px;margin:0 auto;padding:0 16px}
header{padding:24px 0 4px}
.logo{font-size:24px;font-weight:800;letter-spacing:.5px}
.logo span{background:linear-gradient(90deg,var(--acc),var(--acc2));-webkit-background-clip:text;background-clip:text;color:transparent}
.sub{color:var(--dim);font-size:13px;margin-top:4px}
.topnav{display:flex;gap:10px;margin-top:16px;flex-wrap:wrap}
.navlink{display:inline-block;padding:7px 16px;border-radius:10px;background:var(--card);border:1px solid var(--line);color:var(--dim);font-size:14px}
.navlink b{font-weight:600;opacity:.75;margin-left:2px}
.navlink.on{background:var(--acc);border-color:var(--acc);color:#fff}
.navlink:hover{border-color:var(--acc)}
.fin{position:absolute;opacity:0;pointer-events:none;width:1px;height:1px}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0 4px}
.chip{padding:5px 12px;border-radius:999px;background:var(--card);border:1px solid var(--line);color:var(--dim);font-size:12.5px;cursor:pointer;user-select:none}
.chip:hover{border-color:var(--acc);color:#d5cbff}
.count{color:var(--dim);font-size:12px;margin:10px 0 2px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:14px;padding:12px 0 40px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;display:flex;flex-direction:column;gap:8px;transition:.15s}
.card:hover{border-color:var(--acc);transform:translateY(-2px);background:var(--card2)}
.coverwrap{position:relative;width:100%;aspect-ratio:16/9;border-radius:10px;overflow:hidden;background:#232437;flex:none}
.cover{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;z-index:2;display:block}
.coverfb{position:absolute;inset:0;z-index:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;color:rgba(255,255,255,.92)}
.coverfb svg{width:34px;height:34px}
.coverfb span{font-size:13px;letter-spacing:2px;font-weight:600}
.fb-game{background:linear-gradient(135deg,#7c5cff,#ff5ca8)}
.fb-video{background:linear-gradient(135deg,#2563eb,#22d3ee)}
.fb-art{background:linear-gradient(135deg,#f59e0b,#f43f5e)}
.fb-imageart{background:linear-gradient(135deg,#f472b6,#8b5cf6)}
.fb-music{background:linear-gradient(135deg,#10b981,#0ea5e9)}
.fb-experiment{background:linear-gradient(135deg,#84cc16,#f59e0b)}
.fb-content{background:linear-gradient(135deg,#6366f1,#8b5cf6)}
.fb-dev{background:linear-gradient(135deg,#475569,#6366f1)}
.fb-productivity{background:linear-gradient(135deg,#0ea5e9,#6366f1)}
.fb-other{background:linear-gradient(135deg,#64748b,#334155)}
.card h3{margin:0;font-size:16px;line-height:1.45}
.card p{margin:0;color:var(--dim);font-size:13.5px;flex:1}
.meta{display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:12px;color:var(--dim)}
.tag{padding:2px 8px;border-radius:6px;background:#232437;color:#b9bcd4}
.tag.cat{background:rgba(124,92,255,.18);color:#b3a2ff}
.tag.review{background:rgba(245,166,35,.15);color:var(--warn)}
.tag.play{background:rgba(34,211,166,.18);color:#3fe0b5}
.tag.watch{background:rgba(96,165,250,.18);color:#93c5fd}
.tag.code{background:#2a2c3d;color:#a7abc4}
.sec-title{display:flex;align-items:baseline;gap:10px;margin:22px 0 2px;font-size:18px;font-weight:700}
.sec-title small{color:var(--dim);font-weight:400;font-size:12.5px}
.sec-title .dot{width:8px;height:8px;border-radius:50%;display:inline-block}
.sec-video .dot{background:#60a5fa}
.sec-play .dot{background:var(--acc2)}
.score{font-weight:700;color:var(--acc2);margin-left:auto}
.detail{display:none;max-width:760px;margin:0 auto;padding:24px 16px 60px}
.detail:target{display:block}
.detail h1{font-size:24px;line-height:1.4;margin:14px 0 8px;overflow-wrap:anywhere}
.detail .box{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin-top:14px}
.detail .box h2{font-size:14px;color:var(--acc2);margin:0 0 8px;font-weight:600}
.detail .box p{margin:0;color:#cfd1e0;overflow-wrap:anywhere}
.back{display:inline-block;color:var(--dim);font-size:13px;margin-top:6px}
.back:hover{color:var(--tx)}
.btn{display:inline-block;margin-top:14px;padding:9px 18px;border-radius:10px;background:var(--acc);color:#fff;font-size:14px}
.kv{display:grid;grid-template-columns:80px minmax(0,1fr);gap:6px 10px;font-size:13px;color:var(--dim)}
.kv b{color:var(--tx);font-weight:500;word-break:break-word;overflow-wrap:anywhere;min-width:0}
.detail-hint{max-width:760px;margin:40px auto;padding:0 16px;color:var(--dim);text-align:center;font-size:14px}
.detail-hint a{color:var(--acc2);text-decoration:underline}
footer{color:#555869;font-size:12px;padding:0 0 30px;text-align:center}
@media(max-width:520px){.grid{grid-template-columns:1fr}.logo{font-size:21px}.detail h1{font-size:20px}header{padding-top:16px}}
"""


def filter_css(prefix, slugs):
    out = []
    for s in slugs:
        out.append(f'#{prefix}-all:checked ~ .filters label[for="{prefix}-all"],'
                   f'#{prefix}-{s}:checked ~ .filters label[for="{prefix}-{s}"]'
                   f'{{background:var(--acc);border-color:var(--acc);color:#fff}}')
        out.append(f'#{prefix}-{s}:checked ~ .grid .card:not(.c-{s}){{display:none}}')
        out.append(f'#{prefix}-{s}:checked ~ .sec .grid .card:not(.c-{s}){{display:none}}')
        if s == "video":
            out.append(f'#{prefix}-{s}:checked ~ .sec-play{{display:none}}')
        else:
            out.append(f'#{prefix}-{s}:checked ~ .sec-video{{display:none}}')
    return "\n".join(out)


def esc(s):
    return html.escape(str(s or ""), quote=True)


def fmt_date(v):
    if isinstance(v, (int, float)):
        return time.strftime("%Y-%m-%d", time.localtime(v))
    if isinstance(v, str) and v:
        return v[:10]
    return "未知"


def stats_text(item):
    st = item.get("stats") or {}
    parts = []
    if st.get("stars") is not None:
        parts.append(f"★ {st['stars']}")
    if st.get("visits") is not None:
        parts.append(f"访问 {st['visits']}")
    if st.get("play") is not None:
        parts.append(f"播放 {st['play']}")
    if st.get("like") is not None and item["source"] == "bilibili":
        parts.append(f"点赞 {st['like']}")
    if st.get("lang"):
        parts.append(st["lang"])
    return " · ".join(parts)


def safe_id(item, used):
    base = "i-" + re.sub(r"[^A-Za-z0-9_-]+", "-", item["id"]).strip("-")
    sid, n = base, 2
    while sid in used:
        sid = f"{base}-{n}"
        n += 1
    used.add(sid)
    return sid


def cover_block(item):
    slug = slug_of(item["llm"].get("category"))
    islug = ICON_ALIAS.get(slug, slug)
    fb = f'<div class="coverfb fb-{slug}">{ICONS.get(islug, ICONS["other"])}<span>{esc(item["llm"].get("category"))}</span></div>'
    if item.get("cover"):
        return (f'<div class="coverwrap"><img class="cover" referrerpolicy="no-referrer" loading="lazy" '
                f'src="{esc(item["cover"])}" alt="" onerror="this.remove()">{fb}</div>')
    return f'<div class="coverwrap">{fb}</div>'


def access_tag(l):
    at = l.get("access_type") or "code"
    return f'<span class="tag {esc(at)}">{esc(l.get("access_label") or "源码仓库")}</span>'


def card_html(it, sid):
    l = it["llm"]
    slug = slug_of(l.get("category"))
    tags = "".join(f'<span class="tag">{esc(t)}</span>' for t in (l.get("tags") or [])[:3])
    return f"""<a class="card c-{slug}" href="details.html#{sid}">
{cover_block(it)}
<div class="meta"><span class="tag cat">{esc(l.get('category'))}</span>{access_tag(l)}<span class="tag review">待人工确认</span><span class="score">趣味 {esc(l.get('fun_score'))}/10</span></div>
<h3>{esc(l.get('title_zh'))}</h3><p>{esc(l.get('summary_zh'))}</p>
<div class="meta">{tags}</div>
<div class="meta"><span>{esc(it.get('author') or '未知')}</span><span>·</span><span>{esc(SOURCE_LABEL.get(it['source'], it['source']))}</span><span>·</span><span>{esc(fmt_date(it.get('published_at')))}</span></div>
</a>"""


def detail_html(it, sid):
    l = it["llm"]
    is_work = l.get("category_group") == "作品"
    back = '<a class="back" href="index.html">← 返回作品</a>' if is_work else '<a class="back" href="tools.html">← 返回工具与程序</a>'
    attrs = " ".join(f'<span class="tag cat">{esc(a)}</span>' for a in (l.get("ai_attributes") or [])) or "未知"
    tags = " ".join(f'<span class="tag">{esc(t)}</span>' for t in (l.get("tags") or [])) or "无"
    return f"""<div class="detail" id="{sid}">
{back}
<h1>{esc(l.get('title_zh'))}</h1>
<div style="margin-top:14px">{cover_block(it)}</div>
<div class="meta" style="margin-top:10px"><span class="tag cat">{esc(l.get('category'))}</span>{access_tag(l)}<span class="tag review">待人工确认 · 评分未正式发布</span><span class="score">趣味 {esc(l.get('fun_score'))}/10</span></div>
<div class="box"><h2>点进去会看到什么</h2><p>{esc(l.get('access_note') or '未知')}</p></div>
<div class="box"><h2>简介</h2><p>{esc(l.get('summary_zh'))}</p></div>
<div class="box"><h2>AI 属性</h2><p>{attrs}</p></div>
<div class="box"><h2>标签</h2><p>{tags}</p></div>
<div class="box"><h2>原文证据</h2><p>{esc(l.get('ai_evidence') or '未知')}</p></div>
<div class="box"><h2>来源信息</h2><div class="kv">
<div>来源</div><b>{esc(SOURCE_LABEL.get(it['source'], it['source']))}</b>
<div>作者</div><b>{esc(it.get('author') or '未知')}</b>
<div>发布时间</div><b>{esc(fmt_date(it.get('published_at')))}</b>
<div>原始标题</div><b>{esc(it['title'])}</b>
<div>数据</div><b>{esc(stats_text(it) or '未知')}</b>
</div><a class="btn" href="{esc(it['url'])}" target="_blank" rel="noopener">查看原文 ↗</a></div>
</div>"""


def list_page(title, subtitle, nav, radios, filters, count_text, cards, footer="", extra_body=""):
    radio_html = "\n".join(
        f'<input type="radio" name="{radios[0]["name"]}" id="{r["id"]}" class="fin"{" checked" if r.get("checked") else ""}>'
        for r in radios)
    body = extra_body if extra_body else f'<div class="grid">\n{cards}\n</div>'
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><meta name="description" content="{esc(subtitle)}">
<link rel="stylesheet" href="style.css"></head>
<body><div class="wrap">
<header><div class="logo">AI <span>奇趣</span></div><div class="sub">{esc(subtitle)}</div>{nav}</header>
<main>
{radio_html}
<nav class="filters">{filters}</nav>
<div class="count">{esc(count_text)}</div>
{body}
</main>
<footer>{esc(footer or "AI 奇趣 · 静态站点")}</footer>
</div></body></html>"""


def topnav(active, n_work, n_tool):
    w = ' on' if active == 'works' else ''
    t = ' on' if active == 'tools' else ''
    return (f'<nav class="topnav"><a class="navlink{w}" href="index.html">奇趣作品 <b>{n_work}</b></a>'
            f'<a class="navlink{t}" href="tools.html">工具库 <b>{n_tool}</b></a></nav>')


def main():
    items = json.loads((DATA / "items.json").read_text(encoding="utf-8"))
    pub = [i for i in items if i.get("llm", {}).get("relevant") is True and i.get("status") != "rejected"]
    works = sorted([i for i in pub if i["llm"].get("category_group") == "作品"],
                   key=lambda i: (-i["llm"]["fun_score"], i.get("id", "")))
    tools = sorted([i for i in pub if i["llm"].get("category_group") == "工具"],
                   key=lambda i: (-i["llm"]["fun_score"], i.get("id", "")))
    used = set()
    sid_of = {i["id"]: safe_id(i, used) for i in pub}

    # 首页：视频独立区块（不与其他作品抢排序）+ 可玩/可互动区块
    videos = [i for i in works if i["llm"].get("category") == "视频"]
    playable_works = [i for i in works if i["llm"].get("category") != "视频"]
    wcats = ordered_cats({i["llm"].get("category") or "其他" for i in works}, WORK_ORDER)
    wradios = [{"name": "wf", "id": "wf-all", "checked": True}] + [
        {"name": "wf", "id": f"wf-{slug_of(c)}"} for c in wcats]
    wfilters = f'<label class="chip" for="wf-all">全部 {len(works)}</label>' + "".join(
        f'<label class="chip" for="wf-{slug_of(c)}">{esc(c)} {sum(1 for i in works if (i["llm"].get("category") or "其他") == c)}</label>'
        for c in wcats)
    vcards = "\n".join(card_html(i, sid_of[i["id"]]) for i in videos)
    pcards = "\n".join(card_html(i, sid_of[i["id"]]) for i in playable_works)
    index_html = list_page(
        "AI 奇趣 · 能玩能看的 AI 作品",
        "只放能看、能玩的 AI 作品：视频是短片/演示，标「直接体验」的才能在网页里直接运行 · 评分待人工确认",
        topnav("works", len(works), len(tools)), wradios, wfilters,
        f"视频 {len(videos)} 条 · 其他作品 {len(playable_works)} 条 · 各自按趣味分排序 · 评分均为待人工确认",
        "",
        extra_body=f"""<section class="sec sec-video"><h2 class="sec-title"><span class="dot"></span>AI 视频 · 可看 <small>短片 / 动画 / MV / 电影片段，点开是视频，不是在线小游戏</small></h2>
<div class="grid">
{vcards}
</div></section>
<section class="sec sec-play"><h2 class="sec-title"><span class="dot"></span>可玩 / 可互动 <small>标「直接体验」的可直接在网页里运行，源码仓库需自行部署</small></h2>
<div class="grid">
{pcards}
</div></section>""")

    # 工具库：二级入口（工具 = 网页在线可用，程序 = 源码/本地运行）
    tcats = ordered_cats({i["llm"].get("category") or "其他" for i in tools}, TOOL_ORDER)
    tradios = [{"name": "tf", "id": "tf-all", "checked": True}] + [
        {"name": "tf", "id": f"tf-{slug_of(c)}"} for c in tcats]
    tfilters = f'<label class="chip" for="tf-all">全部 {len(tools)}</label>' + "".join(
        f'<label class="chip" for="tf-{slug_of(c)}">{esc(c)} {sum(1 for i in tools if (i["llm"].get("category") or "其他") == c)}</label>'
        for c in tcats)
    tools_html = list_page(
        "AI 奇趣 · 工具与程序",
        "工具：网页端打开即用；程序：开源项目/本地运行的软件 · 评分待人工确认",
        topnav("tools", len(works), len(tools)), tradios, tfilters,
        f"共 {len(tools)} 项 · 按趣味分排序 · 评分均为待人工确认",
        "\n".join(card_html(i, sid_of[i["id"]]) for i in tools))

    # 详情页集合（:target 显示）
    details_html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI 奇趣 · 详情</title><link rel="stylesheet" href="style.css"></head>
<body><div class="wrap">
<header><div class="logo">AI <span>奇趣</span></div><div class="sub">能玩能看的 AI 作品 · 工具库 · 评分待人工确认</div>{topnav("", len(works), len(tools))}</header>
{chr(10).join(detail_html(i, sid_of[i["id"]]) for i in pub)}
<div class="detail-hint">从 <a href="index.html">奇趣作品</a> 或 <a href="tools.html">工具库</a> 点一条进来吧。</div>
<footer>AI 奇趣 · 静态站点</footer>
</div></body></html>"""

    css = CSS + "\n" + filter_css("wf", [slug_of(c) for c in wcats]) + "\n" + \
        filter_css("tf", [slug_of(c) for c in tcats]) + "\n"

    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir(parents=True)
    (SITE / "style.css").write_text(css, encoding="utf-8")
    (SITE / "index.html").write_text(index_html, encoding="utf-8")
    (SITE / "tools.html").write_text(tools_html, encoding="utf-8")
    (SITE / "details.html").write_text(details_html, encoding="utf-8")
    review_src = ROOT / "review" / "review.html"
    if review_src.exists():
        shutil.copyfile(review_src, SITE / "review.html")

    out = []
    for it in pub:
        l = it["llm"]
        out.append({
            "id": it["id"], "sid": sid_of[it["id"]], "title": l["title_zh"], "summary": l["summary_zh"],
            "category": l.get("category") or "其他", "group": l.get("category_group") or "其他",
            "tags": l.get("tags") or [], "score": l["fun_score"],
            "access_type": l.get("access_type") or "code", "access_label": l.get("access_label") or "源码仓库",
            "access_note": l.get("access_note") or "", "playable": bool(l.get("playable")),
            "source": it["source"], "source_label": SOURCE_LABEL.get(it["source"], it["source"]),
            "author": it.get("author") or "", "date": fmt_date(it.get("published_at")),
            "url": it["url"], "cover": it.get("cover") or "", "raw_title": it["title"],
            "attrs": l.get("ai_attributes") or [], "evidence": l.get("ai_evidence") or "未知",
            "stats": stats_text(it), "status": "pending_review",
        })
    (SITE / "items.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")

    review = [{"id": i["id"], "title_zh": i["title"], "category": i["category"], "group": i["group"],
               "fun_score": i["score"], "url": i["url"], "status": "pending_review"} for i in out]
    (DATA / "review_queue.json").write_text(json.dumps(review, ensure_ascii=False, indent=1), encoding="utf-8")
    files = [p for p in SITE.rglob("*") if p.is_file()]
    print(f"built: works={len(works)} tools={len(tools)} total={len(pub)}, files={len(files)}, "
          f"{sum(p.stat().st_size for p in files)/1024:.1f} KiB")
    from collections import Counter
    print("work cats:", json.dumps(dict(Counter(i['llm']['category'] for i in works)), ensure_ascii=False))
    print("tool cats:", json.dumps(dict(Counter(i['llm']['category'] for i in tools)), ensure_ascii=False))


if __name__ == "__main__":
    main()
