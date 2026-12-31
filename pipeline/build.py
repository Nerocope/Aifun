"""静态站点构建（唯一入口，纸上策展档案）。

- 普通构建：只读取 data/items.json 与封面校验缓存 data/cover_cache.json，输出到 site/；
  不联网、不写回 data/items.json，缓存缺失时保留全部条目并在报告中标明「未校验」。
- 显式 `python pipeline/build.py --fetch-covers`：补取缺失封面并联网校验可达性，
  写回 data/items.json、更新 data/cover_cache.json 与 data/cover_report.json，再构建站点。
- 零 JavaScript：分类筛选走静态多页链接，详情页用 CSS :target 切换锚点视图。
"""
from __future__ import annotations

import hashlib
import html
import http.cookiejar
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import freshness  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_PATH = os.path.join(ROOT, "data", "items.json")
COVER_CACHE_PATH = os.path.join(ROOT, "data", "cover_cache.json")
DEFAULT_PARENT_SITE = "../"
PARENT_SITE_HREF = DEFAULT_PARENT_SITE
COVER_REPORT_PATH = os.path.join(ROOT, "data", "cover_report.json")
SITE_DIR = os.path.join(ROOT, "site")

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, image/*, */*",
}

SOURCE_META = {
    "bilibili": {"zh": "B 站", "en": "BILIBILI", "domain": "bilibili.com"},
    "modelscope": {"zh": "魔搭创空间", "en": "MODELSCOPE", "domain": "modelscope.cn"},
    "github": {"zh": "GitHub", "en": "GITHUB", "domain": "github.com"},
    "qbitai": {"zh": "量子位", "en": "QBITAI", "domain": "qbitai.com"},
}

CATEGORY_SLUGS = {
    "视频": "video",
    "游戏": "game",
    "实验": "lab",
    "艺术": "art",
    "图像艺术": "image",
    "音乐": "music",
    "工具": "tool",
    "程序": "program",
    "开发工具": "devtool",
    "内容创作工具": "creator",
    "其他": "other",
}


def slug_for(cat: str) -> str:
    """分类 → 唯一 slug；未知分类用稳定哈希兜底，避免多个未知分类落到同一个 other。"""
    slug = CATEGORY_SLUGS.get(cat)
    if slug:
        return slug
    base = "cat-" + hashlib.sha1(cat.encode("utf-8")).hexdigest()[:6]
    slug, n = base, 2
    while slug in CATEGORY_SLUGS.values():
        slug = f"{base}-{n}"
        n += 1
    CATEGORY_SLUGS[cat] = slug
    return slug


def validate_category_slugs(entries: list) -> None:
    """校验分类与 slug / 文件名一一对应，防止未知分类互相覆盖页面。"""
    cats = sorted({e["category"] for e in entries})
    mapping = {c: slug_for(c) for c in cats}
    if len(set(mapping.values())) != len(mapping):
        raise ValueError(f"分类 slug 冲突：{mapping}")
    for group, gkey in (("作品", "works"), ("工具", "tools")):
        names = [f"{gkey}-{mapping[c]}.html" for c in cats if any(e["group"] == group and e["category"] == c for e in entries)]
        if len(set(names)) != len(names):
            raise ValueError(f"{group} 分类页面文件名冲突：{names}")

BOOKPLATE_GLYPH = {
    "游戏": "戏", "程序": "码", "工具": "具", "开发工具": "具",
    "内容创作工具": "创", "艺术": "艺", "图像艺术": "画",
    "实验": "验", "音乐": "音", "视频": "影", "其他": "物",
}

ACCESS_META = {
    "play": ("可直接玩", "可直接玩", "acc-play"),
    "watch": ("只能看演示", "只能看演示", "acc-watch"),
    "code": ("纯源码仓库", "纯源码仓库", "acc-code"),
}


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def valid_url(url) -> str:
    if not isinstance(url, str):
        return ""
    url = url.strip()
    return url if url.startswith("http://") or url.startswith("https://") else ""


def norm_https(url: str) -> str:
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def http_get(url: str, timeout: int = 15, referer: str | None = None) -> bytes:
    headers = dict(UA)
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def http_json(url: str, timeout: int = 15, referer: str | None = None) -> dict:
    return json.loads(http_get(url, timeout=timeout, referer=referer).decode("utf-8", "replace"))


def check_image_url(url: str) -> tuple[bool, str]:
    """模拟浏览器 no-referrer 请求，确认封面无需 Referer 即可返回图片。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"], "Range": "bytes=0-63"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            status = getattr(resp, "status", 200)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            head = resp.read(64)
            if status not in (200, 206):
                return False, f"HTTP 状态码 {status}"
            if "image" not in ctype and not head.startswith((b"\xff\xd8", b"\x89PNG", b"GIF8", b"RIFF", b"WEBP")):
                return False, f"响应非图片（Content-Type: {ctype or '未知'}）"
            return True, "ok"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def is_video_item(it: dict) -> bool:
    llm = it.get("llm") or {}
    return it.get("source") == "bilibili" or llm.get("category") == "视频"


BILI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.bilibili.com/",
}


def make_bili_opener():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = list(BILI_HEADERS.items())
    try:
        opener.open("https://www.bilibili.com/", timeout=15).read(1024)
    except Exception:
        pass
    return opener


def load_cover_cache() -> dict:
    if not os.path.exists(COVER_CACHE_PATH):
        return {"generated_at": "", "checked": {}, "filled": []}
    try:
        with open(COVER_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("bad cache")
        data.setdefault("generated_at", "")
        data.setdefault("checked", {})
        data.setdefault("filled", [])
        return data
    except Exception:
        return {"generated_at": "", "checked": {}, "filled": []}


def save_cover_cache(cache: dict) -> None:
    with open(COVER_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


def publish_candidates(items: list) -> list:
    return [
        it for it in items
        if it.get("status") == "pending_review"
        and (it.get("llm") or {}).get("relevant") is True
        and (it.get("llm") or {}).get("category_group") in ("作品", "工具")
    ]


def fetch_missing_covers(items: list) -> tuple[bool, list, dict]:
    """显式命令：补取缺失封面（GitHub 社交预览图 / B 站 view 接口 / 魔搭创空间封面）并写回 items.json。"""
    candidates = publish_candidates(items)
    filled, errors, dirty = [], {}, False
    bili_opener = None
    for it in candidates:
        src = it.get("source")
        cover = norm_https((it.get("cover") or "").strip()) if it.get("cover") else ""
        now_str = time.strftime("%Y-%m-%d %H:%M:%S")
        if src == "github" and not cover:
            m = re.match(r"https?://github\.com/([^/]+)/([^/#?]+)", it.get("url") or "")
            if not m:
                errors[it["id"]] = "GitHub 仓库地址无法解析 owner/repo"
                continue
            owner, repo = m.group(1), m.group(2)
            if repo.endswith(".git"):
                repo = repo[:-4]
            social = f"https://opengraph.githubassets.com/1/{owner}/{repo}"
            ok, msg = check_image_url(social)
            if ok:
                it["cover"] = social
                cover = social
                dirty = True
                filled.append({
                    "id": it["id"], "source": "github", "repo": f"{owner}/{repo}",
                    "cover": social, "via": "opengraph.githubassets.com", "at": now_str,
                })
            else:
                errors[it["id"]] = f"GitHub 社交预览图不可用：{msg}"
        elif src == "bilibili" and not cover:
            m = re.search(r"(BV[0-9A-Za-z]+)", it.get("url") or "")
            bvid = m.group(1) if m else str(it.get("source_id") or "")
            api_url = f"https://api.bilibili.com/x/web-interface/view?bvid={urllib.parse.quote(bvid)}"
            last_err = ""
            for attempt in range(3):
                if bili_opener is None or attempt > 0:
                    time.sleep(2 if attempt == 0 else 4)
                    bili_opener = make_bili_opener()
                try:
                    with bili_opener.open(api_url, timeout=15) as resp:
                        data = json.loads(resp.read().decode("utf-8", "replace"))
                    if data.get("code") == 0:
                        pic = norm_https(((data.get("data") or {}).get("pic") or "").strip())
                        if pic:
                            it["cover"] = pic
                            cover = pic
                            dirty = True
                            filled.append({
                                "id": it["id"], "source": "bilibili", "bvid": bvid,
                                "api": api_url, "cover": pic, "at": now_str,
                            })
                        else:
                            last_err = "B 站接口返回成功但 pic 为空"
                        break
                    last_err = f"B 站接口 code={data.get('code')} message={data.get('message')}"
                except Exception as e:
                    last_err = f"B 站接口异常 {type(e).__name__}: {e}"
                time.sleep(2)
            if not cover:
                errors[it["id"]] = last_err or "B 站封面补取失败"
            time.sleep(0.5)
        elif src == "modelscope" and not cover:
            slug = it.get("source_id") or ""
            api_url = f"https://modelscope.cn/api/v1/studio/{slug}"
            try:
                d = http_json(api_url, timeout=15)
                ms_cover = norm_https((((d.get("Data") or {}).get("CoverImage")) or "").strip()) if d.get("Success") else ""
                if ms_cover:
                    it["cover"] = ms_cover
                    cover = ms_cover
                    dirty = True
                    filled.append({
                        "id": it["id"], "source": "modelscope", "slug": slug,
                        "api": api_url, "cover": ms_cover, "at": now_str,
                    })
                else:
                    errors[it["id"]] = "魔搭详情接口未返回封面"
            except Exception as e:
                errors[it["id"]] = f"魔搭详情接口异常 {type(e).__name__}: {e}"

    if dirty:
        with open(DATA_PATH, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
    return dirty, filled, errors


def validate_covers(items: list) -> dict:
    """联网校验全部候选封面 URL 可达性（no-referrer 环境），返回 {url: {ok, reason, checked_at}}。"""
    candidates = publish_candidates(items)
    urls = sorted({norm_https(it["cover"]) for it in candidates if it.get("cover")})
    checked = {}
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    with ThreadPoolExecutor(max_workers=10) as pool:
        for u, (ok, msg) in zip(urls, pool.map(check_image_url, urls)):
            checked[u] = {"ok": bool(ok), "reason": msg, "checked_at": now_str}
    return checked


def cover_state(it: dict, checked: dict) -> tuple[str, str, str]:
    """返回 (规范化封面 URL, 状态 ok/unverified/failed/missing, 原因)。"""
    cover = norm_https((it.get("cover") or "").strip()) if it.get("cover") else ""
    if not cover:
        return "", "missing", "封面为空"
    rec = checked.get(cover)
    if not rec:
        return cover, "unverified", "未校验（缓存无该封面记录）"
    if rec.get("ok"):
        return cover, "ok", rec.get("reason") or "ok"
    return cover, "failed", rec.get("reason") or "封面不可达"


# ---------------- 数据视图模型 ----------------

def fmt_int(n) -> str:
    if not isinstance(n, (int, float)):
        return ""
    n = int(n)
    if n >= 10000:
        return f"{n / 10000:.1f}万".replace(".0万", "万")
    return f"{n:,}"


def fmt_date(ts) -> str:
    ts = freshness.parse_ts(ts)
    if not ts:
        return ""
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def build_entry(it: dict, now: float, cover_override: str | None = None) -> dict:
    llm = it.get("llm") or {}
    src = it.get("source", "")
    src_meta = SOURCE_META.get(src, {"zh": src or "未知来源", "en": (src or "SRC").upper(), "domain": ""})
    group = llm.get("category_group") or "作品"
    cat = llm.get("category") or "其他"
    cat_slug = slug_for(cat)
    family = "work" if group != "工具" else ("program" if cat in ("程序", "开发工具") else "tool")
    fun = llm.get("fun_score")
    fun = fun if isinstance(fun, (int, float)) else 0
    dec = freshness.decision_of(it, now=now)
    sig = (it.get("liveness") or {}).get("signals") or {}

    acc_type = llm.get("access_type")
    if acc_type in ACCESS_META:
        acc_label, acc_short, acc_cls = ACCESS_META[acc_type]
    else:
        acc_label, acc_short, acc_cls = "访问方式未标注", "未标注", "acc-unknown"

    ts = it.get("timestamps") or {}
    basis_field = dec.get("basis") or ts.get("age_basis") or ""
    basis_labels = {"pubdate": "发布", "created_at": "创建", "updated_at": "最近更新", "pushed_at": "最近提交"}
    basis_label = basis_labels.get(basis_field, "时间基准")
    basis_ts = freshness.parse_ts(ts.get(basis_field)) if basis_field in ts else None
    basis_date = fmt_date(basis_ts)
    age_days = dec.get("age_days")
    age_num = round(float(age_days)) if isinstance(age_days, (int, float)) else None

    # 状态展示文案（只展示状态本身，不解释规则）
    if group == "工具":
        tier = dec.get("tier")
        if tier == "maintained":
            life_text = "维护中"
        elif tier == "stale":
            life_text = "停更降权"
        else:
            life_text = "已停更 / 废弃"
    else:
        tier = dec.get("tier")
        if tier == "fresh":
            life_text = f"新鲜发布（约 {age_num} 天前）" if age_num is not None else "近期新作"
        elif tier == "mid":
            life_text = f"时效降权（约 {age_num} 天前）" if age_num is not None else "时效降权"
        elif tier == "stale":
            life_text = f"久未更新（约 {age_num} 天前）" if age_num is not None else "久未更新"
        else:
            life_text = "发布时间未知"

    # 展示层统计指标
    stats = it.get("stats") or {}
    extra = it.get("extra") or {}
    metrics = []
    if stats.get("play"):
        metrics.append(("播放量", fmt_int(stats.get("play"))))
    if stats.get("like"):
        metrics.append(("点赞", fmt_int(stats.get("like"))))
    if stats.get("stars"):
        metrics.append(("Star", fmt_int(stats.get("stars"))))
    if stats.get("forks"):
        metrics.append(("Fork", fmt_int(stats.get("forks"))))
    if stats.get("visits"):
        metrics.append(("访问量", fmt_int(stats.get("visits"))))
    if stats.get("lang"):
        metrics.append(("语言", str(stats.get("lang"))))

    media_chip = ""
    if extra.get("duration"):
        media_chip = str(extra["duration"])
    elif stats.get("stars"):
        media_chip = f"★ {fmt_int(stats.get('stars'))}"

    demo_urls = []
    for du in sig.get("demo_urls") or []:
        du = valid_url(du)
        if du and du != valid_url(it.get("url")) and du not in demo_urls:
            demo_urls.append(du)

    raw_id = str(it.get("id") or it.get("url") or it.get("title"))
    anchor = "d-" + hashlib.sha1(raw_id.encode("utf-8")).hexdigest()[:10]
    tone = int(hashlib.md5(raw_id.encode("utf-8")).hexdigest()[:2], 16) % 4

    title = llm.get("title_zh") or it.get("title") or "未命名条目"
    orig_title = it.get("title") or ""
    summary = llm.get("summary_zh") or it.get("summary") or ""
    orig_summary = it.get("summary") or ""
    if orig_summary.strip() == summary.strip() or not re.search(r"[A-Za-z]{20}", orig_summary):
        orig_summary = ""

    penalty = dec.get("penalty") or 0
    eff_score = fun - (min(penalty, 3) if dec.get("homepage_ok") else penalty)
    eng = (stats.get("play") or stats.get("stars") or stats.get("visits") or 0) or 0
    raw_cover = cover_override if cover_override is not None else (it.get("cover") or "")
    cover = norm_https(raw_cover.strip()) if isinstance(raw_cover, str) and raw_cover.strip() else ""

    return {
        "id": it.get("id"), "anchor": anchor, "tone": tone, "family": family,
        "group": group, "group_href": "works.html" if group == "作品" else "tools.html",
        "group_key": "works" if group == "作品" else "tools",
        "category": cat, "cat_slug": cat_slug, "cat_href": f"{group_key_href(group)}-{cat_slug}.html",
        "source": src, "source_zh": src_meta["zh"], "source_en": src_meta["en"], "domain": src_meta["domain"],
        "url": valid_url(it.get("url")), "author": it.get("author") or "未知创作者",
        "title": title, "orig_title": orig_title if orig_title.strip() != title.strip() else "",
        "summary": summary, "orig_summary": orig_summary,
        "cover": cover,
        "is_video": is_video_item(it), "media_chip": media_chip,
        "tags": [str(t) for t in (llm.get("tags") or [])[:8]],
        "ai_attrs": [str(t) for t in (llm.get("ai_attributes") or [])[:6]],
        "ai_evidence": (llm.get("ai_evidence") or "") if llm.get("ai_evidence") != "未知" else "",
        "fun": int(fun) if float(fun).is_integer() else fun, "eff_score": eff_score,
        "access_type": acc_type or "", "access_label": acc_label, "access_short": acc_short,
        "access_cls": acc_cls, "access_note": llm.get("access_note") or "",
        "acc_missing": not bool(acc_type),
        "dec": dec, "listed": bool(dec.get("homepage_ok")),
        "life_text": life_text,
        "basis_label": basis_label, "basis_date": basis_date, "age_num": age_num,
        "metrics": metrics, "demo_urls": demo_urls[:3],
        "engagement": eng,
    }


def group_key_href(group: str) -> str:
    return "works" if group == "作品" else "tools"


def rank_key(e: dict):
    return (-round(e["eff_score"], 2), -e["fun"], -e["engagement"])


# ---------------- HTML 片段 ----------------

def media_html(e: dict, big: bool = False, lazy: bool = True) -> str:
    if e["cover"]:
        loading = ' loading="lazy"' if lazy else ""
        chip = f'<span class="media-chip">{esc(e["media_chip"])}</span>' if e["media_chip"] and not big else ""
        return (
            f'<img src="{esc(e["cover"])}" alt="{esc(e["title"])} 封面"{loading} decoding="async">'
            f"{chip}"
        )
    glyph = BOOKPLATE_GLYPH.get(e["category"], "奇")
    lang_metric = next((v for k, v in e["metrics"] if k == "语言"), "")
    sub_bits = [e["source_en"]]
    if lang_metric:
        sub_bits.append(lang_metric)
    for k, v in e["metrics"]:
        if k == "Star":
            sub_bits.append(f"★ {v}")
    bp_cls = " bookplate-lg" if big else ""
    if e["family"] == "work":
        tone_cls = f"tone-{e['tone']}"
    elif e["family"] == "tool":
        tone_cls = f"tone-t{e['tone'] % 2}"
    else:
        tone_cls = f"tone-p{e['tone'] % 2}"
    return (
        f'<div class="bookplate {tone_cls}{bp_cls}" aria-hidden="true">'
        f'<div class="bp-top"><span>{esc(e["category"])}</span><span>{esc(e["source_en"])}</span></div>'
        f'<div class="bp-center"><span class="bp-ring">{esc(glyph)}</span></div>'
        f'<div class="bp-bottom">{" · ".join(esc(x) for x in sub_bits)}</div>'
        f"</div>"
    )


def entry_classes(e: dict) -> str:
    return f'g-{e["family"]} cat-{e["cat_slug"]}'


def kicker_html(e: dict, source_label: str | None = None) -> str:
    src = source_label if source_label is not None else e["source_en"]
    return (
        f'<div class="card-kicker"><span class="kicker-cat"><i class="cat-dot"></i>'
        f'{esc(e["group"])} · {esc(e["category"])}</span><span class="mono">{esc(src)}</span></div>'
    )


def badges_html(e: dict, archive: bool = False) -> str:
    out = [f'<span class="badge {esc(e["access_cls"])}"><i></i>{esc(e["access_short"])}</span>']
    tier = e["dec"]["tier"]
    if archive and not e["listed"]:
        if e["group"] == "工具":
            out.append('<span class="badge danger">已停更 / 废弃</span>')
        else:
            out.append('<span class="badge danger">久未入展</span>')
    elif tier == "mid":
        out.append('<span class="badge warn">时效降权</span>')
    elif tier == "stale":
        out.append('<span class="badge warn">停更降权</span>')
    if e["acc_missing"]:
        pass
    return "".join(out)


def card_html(e: dict, archive: bool = False, lazy: bool = True) -> str:
    d_href = f'details.html#{e["anchor"]}'
    ext = (
        f'<a class="link-ext" href="{esc(e["url"])}" target="_blank" rel="noopener noreferrer" '
        f'title="在新标签页离开本站，打开原页面">直达原页 · 离站 ↗</a>'
        if e["url"] else ""
    )
    chip_cls = " archive-card" if (archive and not e["listed"]) else ""
    return (
        f'<article class="card{chip_cls} {entry_classes(e)}">'
        f'<a class="media" href="{esc(d_href)}" aria-label="查看 {esc(e["title"])} 详情">{media_html(e, lazy=lazy)}</a>'
        f'<div class="card-body">'
        f'{kicker_html(e)}'
        f'<h3 class="card-title"><a href="{esc(d_href)}">{esc(e["title"])}</a></h3>'
        f'<p class="card-sum">{esc(e["summary"] or "暂无简介。")}</p>'
        f'<div class="badges">{badges_html(e, archive=archive)}</div>'
        f'<div class="card-foot">'
        f'<div class="score-mini"><span class="score-label">趣味</span><b>{esc(e["fun"])}</b><small>/10</small></div>'
        f'<div class="card-links"><a class="link-detail" href="{esc(d_href)}">详情 →</a>{ext}</div>'
        f"</div></div></article>"
    )


def similar_card_html(e: dict) -> str:
    """相似推荐精简卡：只保留封面、分类/来源、标题、分数与链接，控制 details.html 体积。"""
    d_href = f'details.html#{e["anchor"]}'
    ext = (
        f'<a class="link-ext" href="{esc(e["url"])}" target="_blank" rel="noopener noreferrer">直达原页 ↗</a>'
        if e["url"] else ""
    )
    return (
        f'<article class="card sim-card {entry_classes(e)}">'
        f'<a class="media" href="{esc(d_href)}" aria-label="查看 {esc(e["title"])} 详情">{media_html(e, lazy=True)}</a>'
        f'<div class="card-body">'
        f'{kicker_html(e)}'
        f'<h3 class="card-title"><a href="{esc(d_href)}">{esc(e["title"])}</a></h3>'
        f'<div class="card-foot"><div class="score-mini"><span class="score-label">趣味</span><b>{esc(e["fun"])}</b><small>/10</small></div>'
        f'<div class="card-links"><a class="link-detail" href="{esc(d_href)}">详情 →</a>{ext}</div></div>'
        f"</div></article>"
    )


def feature_row_html(e: dict, reverse: bool = False) -> str:
    d_href = f'details.html#{e["anchor"]}'
    ext = (
        f'<a class="btn-ext-outline" href="{esc(e["url"])}" target="_blank" rel="noopener noreferrer">直达原页 · 离站 ↗</a>'
        if e["url"] else ""
    )
    rev = " feature-reverse" if reverse else ""
    return (
        f'<article class="feature-card{rev} {entry_classes(e)}">'
        f'<a class="feature-media" href="{esc(d_href)}">{media_html(e, big=True, lazy=False)}</a>'
        f'<div class="feature-body">'
        f'{kicker_html(e, e["source_zh"])}'
        f'<h3><a href="{esc(d_href)}">{esc(e["title"])}</a></h3>'
        f'<p class="feature-sum">{esc(e["summary"])}</p>'
        f'<div class="badges">{badges_html(e)}</div>'
        f'<div class="feature-foot"><div class="feature-score"><b>{esc(e["fun"])}</b><span>趣味分 / 10</span></div>'
        f'<div class="feature-actions"><a class="btn-detail" href="{esc(d_href)}">阅读条目详情 →</a>{ext}</div></div>'
        f"</div></article>"
    )


def masthead(active: str, snapshot: str) -> str:
    def nav(href, key, label):
        cls = ' class="on" aria-current="page"' if active == key else ""
        return f'<a href="{href}"{cls}>{label}</a>'

    parent = ""
    if PARENT_SITE_HREF:
        parent = (
            f'<a class="parent-site" href="{esc(PARENT_SITE_HREF)}" aria-label="返回上级站 Flow" title="返回上级站 Flow">'
            f'<span class="parent-arrow" aria-hidden="true">↖</span><span>Flow</span>'
            f'<span class="parent-tag">上级站</span></a>'
        )

    return (
        f'<header class="masthead">'
        f'<div class="mast-top wrap"><span>AI CURIOSITY ARCHIVE · 独立静态策展</span><span>数据快照 · {esc(snapshot)}</span></div>'
        f'<div class="mast-main wrap">'
        f'<a class="brand" href="index.html"><span class="seal" aria-hidden="true">趣</span>'
        f'<span class="brand-text">AI 奇趣</span><span class="brand-sub">纸上档案</span></a>'
        f'<div class="mast-right"><nav class="site-nav" aria-label="主导航">'
        f'{nav("index.html", "home", "首页")}{nav("works.html", "works", "作品")}'
        f'{nav("tools.html", "tools", "工具")}{nav("details.html", "index", "条目索引")}'
        f"</nav>{parent}</div></div></header>"
    )


def footer_html() -> str:
    return (
        '<footer class="site-footer"><div class="wrap foot-grid">'
        '<div><div class="foot-brand">AI 奇趣 · 纸上档案</div>'
        '<p>一份持续更新的 AI 作品与工具档案。</p></div>'
        "</div></footer>"
    )


def page_shell(title: str, desc: str, active: str, body: str, snapshot: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="referrer" content="no-referrer">\n'
        f"<title>{esc(title)}</title>\n"
        f'<meta name="description" content="{esc(desc)}">\n'
        '<link rel="stylesheet" href="assets/style.css">\n'
        f"</head>\n<body>\n{masthead(active, snapshot)}\n<main>\n{body}\n</main>\n{footer_html()}\n</body>\n</html>\n"
    )


def cat_filter_bar(group: str, cats: list, current_slug: str, all_count: int) -> str:
    gkey = group_key_href(group)
    all_href = f"{gkey}.html"
    items = []
    all_cls = ' class="cat-link on" aria-current="page"' if current_slug == "" else ' class="cat-link"'
    items.append(f'<a href="{all_href}"{all_cls}>全部 <small>{all_count}</small></a>')
    for cat, href, cnt in cats:
        cls = ' class="cat-link on" aria-current="page"' if current_slug == href.split("-", 1)[1][:-5] else ' class="cat-link"'
        items.append(f'<a href="{href}"{cls}>{esc(cat)} <small>{cnt}</small></a>')
    return f'<nav class="cat-bar" aria-label="按主分类筛选">{"".join(items)}</nav>'


def access_legend() -> str:
    return (
        '<div class="access-legend" aria-label="访问方式图例">'
        '<span class="legend-title">访问方式</span>'
        '<span class="badge acc-play"><i></i>可直接玩</span>'
        '<span class="badge acc-watch"><i></i>只能看演示</span>'
        '<span class="badge acc-code"><i></i>纯源码仓库</span>'
        "</div>"
    )


def detail_view_html(e: dict, similar: list) -> str:
    d_back = e["group_href"]
    ext_btn = ""
    if e["url"]:
        ext_btn = (
            f'<a class="cta-primary" href="{esc(e["url"])}" target="_blank" rel="noopener noreferrer">'
            f"直达原页 · 离开本站 ↗</a>"
            f'<p class="cta-note">将离开本站并打开外部网站（{esc(e["domain"] or "原站")}），请留意第三方账号与权限提示。</p>'
        )

    demo_links = ""
    if e["demo_urls"]:
        links = "".join(
            f'<li><a href="{esc(du)}" target="_blank" rel="noopener noreferrer">{esc(du)} ↗（离站）</a></li>'
            for du in e["demo_urls"]
        )
        demo_links = (
            '<div class="demo-box"><h3>页面中另附的体验地址</h3>'
            f'<ul>{links}</ul><p class="muted-note">以上为条目内另附的体验地址，将在新标签页离开本站打开。</p></div>'
        )

    access_note = e["access_note"]
    if e["acc_missing"]:
        access_note = f"该条目未标注访问方式，链接指向{esc(e['source_zh'])}页面，实际交互形态与是否需要登录以原站为准。"
    elif not access_note:
        access_note = "该条目未提供具体访问说明，请点击直达原页后按原站提示操作。"

    metrics_rows = "".join(
        f"<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>" for k, v in e["metrics"]
    )
    tick_html = "".join(f'<i class="{"on" if i < round(float(e["fun"])) else ""}"></i>' for i in range(10))

    tags_html = "".join(f'<span class="tag">{esc(t)}</span>' for t in e["tags"])
    ai_html = ""
    if e["ai_attrs"] or e["ai_evidence"]:
        attrs = "".join(f'<span class="tag tag-soft">{esc(t)}</span>' for t in e["ai_attrs"])
        ev = f'<p class="muted-note">AI 属性线索：{esc(e["ai_evidence"])}</p>' if e["ai_evidence"] else ""
        ai_html = f'<div class="tags">{attrs}</div>{ev}'

    sim_html = "".join(similar_card_html(s) for s in similar)
    sim_section = (
        f'<section class="sim-section"><div class="sec-head"><div class="sec-title-wrap">'
        f'<span class="sec-no">SIMILAR</span><h2>相似推荐</h2></div><span class="sec-sub">延伸阅读</span></div>'
        f'<div class="grid-3 sim-grid">{sim_html}</div></section>'
        if similar else ""
    )

    orig_title_html = f'<p class="d-orig-title">{esc(e["orig_title"])}</p>' if e["orig_title"] else ""
    orig_sum_html = f'<p class="d-orig-sum">{esc(e["orig_summary"])}</p>' if e["orig_summary"] else ""
    basis_str = f"{e['basis_label']}于 {e['basis_date']}" if e["basis_date"] else "时间未记录"
    tags_section = (
        f'<section class="d-block"><h2>标签与 AI 线索</h2><div class="tags">{tags_html}</div>{ai_html}</section>'
        if tags_html or ai_html else ""
    )

    return (
        f'<article class="detail-view {entry_classes(e)}" id="{e["anchor"]}">'
        f'<nav class="crumbs" aria-label="返回导航"><a href="{esc(d_back)}">← 返回{e["group"]}列表</a>'
        f'<span>/</span><a href="{esc(e["cat_href"])}">{esc(e["category"])}分类</a>'
        f'<span>/</span><a href="details.html">全部条目索引</a></nav>'
        f'<header class="d-head">'
        f'<div class="d-kicker"><span><i class="cat-dot"></i>{esc(e["group"])} · {esc(e["category"])}</span><span class="dot-sep">·</span><span>{esc(e["source_zh"])}</span></div>'
        f'<h1>{esc(e["title"])}</h1>{orig_title_html}'
        f'<p class="d-byline">创作者 <b>{esc(e["author"])}</b><span>·</span>{esc(basis_str)}</p>'
        f"</header>"
        f'<div class="d-top-grid">'
        f'<div class="d-left-col">'
        f'<div class="d-media">{media_html(e, big=True, lazy=False)}</div>'
        f'<div class="d-main">'
        f'<section class="d-block"><h2>简介</h2><p class="d-lead">{esc(e["summary"] or "暂无中文简介。")}</p>{orig_sum_html}</section>'
        f'<section class="d-block"><h2>怎么打开它</h2><div class="access-box">'
        f'<div class="badges">{badges_html(e, archive=not e["listed"])}</div>'
        f"<p>{esc(access_note)}</p></div>{demo_links}</section>"
        f"{tags_section}"
        f"</div></div>"
        f'<aside class="d-aside">'
        f'<div class="score-panel"><div class="panel-label">趣味分 · FUN SCORE</div>'
        f'<div class="score-big"><b>{esc(e["fun"])}</b><small>/ 10</small></div>'
        f'<div class="ticks" aria-hidden="true">{tick_html}</div></div>'
        f'<div class="aside-cta-wrap">{ext_btn}</div>'
        f'<dl class="fact-list">'
        f"<div><dt>访问方式</dt><dd>{esc(e['access_short'])}</dd></div>"
        f"<div><dt>状态</dt><dd>{esc(e['life_text'])}</dd></div>"
        f"<div><dt>来源</dt><dd>{esc(e['source_zh'])}</dd></div>"
        f"<div><dt>创作者</dt><dd class='wrap-dd'>{esc(e['author'])}</dd></div>"
        f"{metrics_rows}</dl>"
        f"</aside></div>{sim_section}</article>"
    )


# ---------------- 页面构建 ----------------

def group_cats(items: list, group: str) -> list:
    g_items = [e for e in items if e["group"] == group and e["listed"]]
    cats = {}
    for e in g_items:
        cats[e["category"]] = cats.get(e["category"], 0) + 1
    ordered = sorted(cats.items(), key=lambda kv: (-kv[1], kv[0]))
    gkey = group_key_href(group)
    return [(cat, f"{gkey}-{slug_for(cat)}.html", cnt) for cat, cnt in ordered]


def group_page(group: str, cat_name: str | None, items: list, snapshot: str, all_group_items: list) -> str:
    gkey = group_key_href(group)
    listed_group = [e for e in all_group_items if e["group"] == group and e["listed"]]
    archive_group = [e for e in all_group_items if e["group"] == group and not e["listed"]]
    cats = group_cats(all_group_items, group)
    cur_slug = slug_for(cat_name) if cat_name else ""

    if cat_name:
        pool = [e for e in listed_group if e["category"] == cat_name]
        pool_archive = [e for e in archive_group if e["category"] == cat_name]
        heading = f"{group} · {cat_name}"
        intro = f"当前正在浏览「{cat_name}」分类，共 {len(pool)} 件。"
        title = f"{group} - {cat_name} | AI 奇趣"
        active = gkey
    else:
        pool = listed_group
        pool_archive = archive_group
        if group == "作品":
            heading = "作品 · 纸上画廊"
            intro = f"AI 做的游戏、短片、实验与小艺术品，共 {len(pool)} 件。"
        else:
            heading = "工具 · 顺手的家伙"
            intro = f"能直接上手的小工具与开源程序，共 {len(pool)} 件。"
        title = f"{group} | AI 奇趣"
        active = gkey

    filter_bar = cat_filter_bar(group, cats, cur_slug, len(listed_group))
    legend = access_legend()

    if pool:
        lead = feature_row_html(pool[0])
        rest_cards = "".join(card_html(e, lazy=(i >= 5)) for i, e in enumerate(pool[1:]))
        listing = f'<div class="lead-wrap">{lead}</div><div class="grid-3">{rest_cards}</div>'
    else:
        listing = '<p class="empty-note">该分类暂无在展条目，可展开下方封存档案查看。</p>'

    vault_html = ""
    if pool_archive:
        vault_cards = "".join(card_html(e, archive=True) for e in pool_archive)
        vault_html = (
            f'<details class="vault" id="vault"><summary>'
            f'<span class="vault-title">封存档案</span>'
            f'<span class="vault-count">共 {len(pool_archive)} 件 · 点击展开 / 收起</span>'
            f'</summary><div class="grid-3">{vault_cards}</div></details>'
        )

    body = (
        f'<div class="wrap group-page">'
        f'<header class="group-hero"><div class="group-kicker mono">{("WORKS GALLERY" if group == "作品" else "TOOLS INDEX")} / {esc(group)}</div>'
        f'<div class="group-hero-row"><h1>{esc(heading)}</h1><div class="group-total"><b>{len(pool)}</b><span>件在展</span></div></div>'
        f'<p class="group-intro">{esc(intro)}</p></header>'
        f"{filter_bar}{legend}{listing}{vault_html}"
        f"</div>"
    )
    return page_shell(title, f"{group}分类浏览与筛选", active, body, snapshot)


def home_page(items: list, snapshot: str) -> str:
    works = [e for e in items if e["group"] == "作品" and e["listed"]]
    tools = [e for e in items if e["group"] == "工具" and e["listed"]]
    covers_works = [e for e in works if e["cover"]]
    bili_vids = [e for e in works if e["source"] == "bilibili" and e["category"] == "视频" and e["fun"] >= 7]
    bili_vids.sort(key=lambda e: (-e["fun"], -e["engagement"]))
    spotlight = bili_vids[0] if bili_vids else (covers_works[0] if covers_works else works[0])
    side_picks = [e for e in works if e["id"] != spotlight["id"]][:3]
    work_grid = [e for e in works if e["id"] != spotlight["id"]][:6]
    tool_grid = tools[:6]

    side_list = "".join(
        f'<li><span class="toc-no">0{i + 2}</span><div class="toc-body">'
        f'<a href="details.html#{esc(e["anchor"])}" class="toc-title">{esc(e["title"])}</a>'
        f'<div class="toc-meta">{esc(e["category"])} · {esc(e["source_zh"])} · <b>趣味 {esc(e["fun"])}</b></div></div></li>'
        for i, e in enumerate(side_picks)
    )

    vault_count = sum(1 for e in items if not e["listed"])

    body = (
        f'<div class="wrap home-page">'
        f'<section class="hero">'
        f'<div class="hero-left">'
        f'<div class="hero-kicker"><span class="red-tick"></span>第 2026 冬季辑 · AI CURIOSITIES</div>'
        f'<h1>机器做的<br><em>怪东西</em>与好东西。</h1>'
        f'<p class="hero-dek">一份持续更新的 AI 作品与工具档案。不追宏大叙事，只收那些让人想点进去玩一下、或者忍不住多看一眼的东西。</p>'
        f'<div class="hero-cta-row"><a class="btn-ink" href="works.html">逛作品画廊</a><a class="btn-line" href="tools.html">找顺手的工具 →</a></div>'
        f'<div class="stat-stack">'
        f'<a class="stat-cell" href="works.html"><b>{len(works)}</b><span>件作品在展</span></a>'
        f'<a class="stat-cell" href="tools.html"><b>{len(tools)}</b><span>件工具在册</span></a>'
        f'<div class="stat-cell"><b>{vault_count}</b><span>件封存档案</span></div>'
        f'</div>'
        f'<div class="hero-toc" aria-label="本期高分速览"><div class="toc-head">本期高分速览</div><ol class="toc-list">{side_list}</ol></div>'
        f'</div>'
        f'<article class="cover-story {entry_classes(spotlight)}">'
        f'<div class="cs-label"><span>封面头条 · COVER</span><a href="works.html">查看全部作品 →</a></div>'
        f'<a class="cs-media" href="details.html#{spotlight["anchor"]}">{media_html(spotlight, big=True, lazy=False)}</a>'
        f'<div class="cs-body">'
        f'{kicker_html(spotlight, spotlight["source_zh"])}'
        f'<h3><a href="details.html#{spotlight["anchor"]}">{esc(spotlight["title"])}</a></h3>'
        f'<p>{esc(spotlight["summary"])}</p>'
        f'<div class="cs-foot"><div class="feature-score"><b>{esc(spotlight["fun"])}</b><span>趣味分 / 10</span></div>'
        f'<div class="feature-actions"><a class="btn-detail" href="details.html#{spotlight["anchor"]}">详情 →</a>'
        + (
            f'<a class="btn-ext-outline" href="{esc(spotlight["url"])}" target="_blank" rel="noopener noreferrer">直达原页 · 离站 ↗</a>'
            if spotlight["url"] else ""
        )
        + f"</div></div></div></article>"
        f'</section>'
        f'<section class="home-sec">'
        f'<div class="sec-head"><div class="sec-title-wrap"><span class="sec-no">01</span><h2>作品精选</h2></div>'
        f'<div class="sec-links"><a href="works-video.html">视频</a><a href="works-game.html">游戏</a><a href="works-art.html">艺术</a><a class="sec-more" href="works.html">全部 →</a></div></div>'
        f'<div class="grid-3">' + "".join(card_html(e) for e in work_grid) + "</div></section>"
        f'<section class="home-sec tools-band">'
        f'<div class="sec-head"><div class="sec-title-wrap"><span class="sec-no">02</span><h2>工具精选</h2></div>'
        f'<div class="sec-links"><a href="tools-tool.html">工具</a><a href="tools-program.html">程序</a><a class="sec-more" href="tools.html">全部 →</a></div></div>'
        f'<div class="grid-3">' + "".join(card_html(e) for e in tool_grid) + "</div></section>"
        f'<section class="home-sec about-band">'
        f'<div class="about-col"><h2>访问方式图例</h2>{access_legend()}</div>'
        f"</section></div>"
    )
    return page_shell("AI 奇趣 · 纸上档案", "AI 作品与工具独立静态档案", "home", body, snapshot)


def details_page(items: list, snapshot: str) -> str:
    listed = [e for e in items if e["listed"]]
    index_groups = {}
    for e in items:
        index_groups.setdefault((e["group"], e["category"]), []).append(e)

    idx_blocks = []
    for (group, cat), arr in sorted(index_groups.items(), key=lambda kv: (kv[0][0] != "作品", -len(kv[1]))):
        arr_sorted = sorted(arr, key=lambda x: (-x["listed"], -x["fun"]))
        rows = "".join(
            f'<li><a href="#{esc(e["anchor"])}">{esc(e["title"])}</a>'
            f'<span class="idx-meta">{esc(e["source_zh"])} · 趣味 {esc(e["fun"])}{"" if e["listed"] else " · 封存"}</span></li>'
            for e in arr_sorted
        )
        cat_link = f'{group_key_href(group)}-{slug_for(cat)}.html'
        idx_blocks.append(
            f'<section class="idx-block"><h3><a href="{cat_link}">{esc(group)} / {esc(cat)}（{len(arr)}）</a></h3>'
            f'<ul class="idx-list">{rows}</ul></section>'
        )

    # 相似推荐：同组优先 + 同分类加分 + 标签/AI 属性重合
    listed_only = [e for e in items if e["listed"]]
    views = []
    for e in items:
        etags = set(e["tags"]) | set(e["ai_attrs"])
        scored = []
        for other in listed_only:
            if other["id"] == e["id"]:
                continue
            otags = set(other["tags"]) | set(other["ai_attrs"])
            inter = len(etags & otags)
            same_cat = other["category"] == e["category"]
            same_group = other["group"] == e["group"]
            if not same_group and inter == 0:
                continue
            sc = (4 if same_cat else 0) + inter * 2 + (1 if same_group else 0) + other["fun"] * 0.08
            if sc > 0:
                scored.append((sc, other["fun"], other))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        similar = [x[2] for x in scored[:3]]
        views.append(detail_view_html(e, similar))

    body = (
        '<div class="wrap details-wrap">'
        + "".join(views)
        + '<div class="detail-index">'
        f'<header class="group-hero"><div class="group-kicker mono">INDEX / ALL ENTRIES</div>'
        f'<div class="group-hero-row"><h1>条目总索引</h1><div class="group-total"><b>{len(listed)}</b><span>件在展</span></div></div>'
        '<p class="group-intro">点击任意条目即可展开完整详情。</p></header>'
        f'<div class="idx-grid">{"".join(idx_blocks)}</div>'
        "</div>"
        + "</div>"
    )
    return page_shell("条目详情与总索引 | AI 奇趣", "条目完整详情与相似推荐", "index", body, snapshot)


CSS = r"""
:root {
  --paper: #F4F0E6;
  --paper-2: #FBF9F4;
  --paper-3: #ECE6D9;
  --ink: #1B1A17;
  --ink-2: #403B33;
  --muted: #756E61;
  --line: #D9D2C3;
  --line-strong: #1B1A17;
  --accent: #C93322;
  --accent-dark: #A32719;
  --green: #2E6A4D;
  --ochre: #98661A;
  --steel: #4E5D70;
  --serif: "Bodoni MT", "Georgia", "Songti SC", "STSong", "SimSun", serif;
  --sans: "Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", system-ui, sans-serif;
  --mono: "Consolas", "Courier New", monospace;
  --r: 4px;
  --sp-1: 8px; --sp-2: 12px; --sp-3: 16px; --sp-4: 24px; --sp-5: 32px; --sp-6: 48px; --sp-7: 72px; --sp-8: 96px;
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; background: var(--paper); }
body {
  margin: 0; background: var(--paper); color: var(--ink);
  font-family: var(--sans); font-size: 15px; line-height: 1.7;
  -webkit-font-smoothing: antialiased; text-rendering: optimizeLegibility;
}
img { max-width: 100%; }
a { color: inherit; text-decoration: none; }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.wrap { width: min(1240px, calc(100% - 64px)); margin: 0 auto; }
.mono { font-family: var(--mono); letter-spacing: 0.04em; }

/* Masthead */
.masthead { border-bottom: 2px solid var(--ink); margin-bottom: 0; }
.mast-top {
  display: flex; justify-content: space-between; align-items: center;
  font-family: var(--mono); font-size: 11px; letter-spacing: 0.14em; color: var(--muted);
  padding: 10px 0; border-bottom: 1px solid var(--line);
}
.mast-main { display: flex; justify-content: space-between; align-items: center; padding: 20px 0 18px; gap: 24px; }
.mast-right { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; justify-content: flex-end; }
.parent-site {
  display: inline-flex; align-items: center; gap: 5px; padding: 6px 12px;
  border: 1px dashed var(--ink-2); border-radius: 999px; font-size: 12.5px; font-weight: 700;
  color: var(--ink-2); background: var(--paper-2); white-space: nowrap;
}
.parent-site:hover { border-color: var(--accent); color: var(--accent); }
.parent-arrow { font-family: var(--mono); font-size: 12px; }
.parent-tag { font-weight: 400; font-size: 10.5px; color: var(--muted); letter-spacing: 0.04em; }
.brand { display: inline-flex; align-items: center; gap: 14px; }
.seal {
  width: 40px; height: 40px; background: var(--accent); color: #FFF9F2;
  font-family: "SimSun", serif; font-weight: bold; font-size: 24px; line-height: 40px;
  text-align: center; border-radius: 3px; box-shadow: inset 0 0 0 2px rgba(255,249,242,.35);
}
.brand-text { font-family: var(--serif); font-size: 32px; font-weight: bold; letter-spacing: 0.04em; line-height: 1; }
.brand-sub { font-size: 12px; color: var(--muted); letter-spacing: 0.18em; border-left: 1px solid var(--line); padding-left: 14px; }
.site-nav { display: flex; align-items: center; gap: 30px; font-size: 15px; font-weight: 700; }
.site-nav a { padding: 6px 2px; border-bottom: 2px solid transparent; color: var(--ink-2); }
.site-nav a:hover { color: var(--accent); }
.site-nav a.on { color: var(--accent); border-bottom-color: var(--accent); }

/* Hero */
.hero {
  display: grid; grid-template-columns: 0.92fr 1.08fr; gap: 44px; align-items: center;
  padding: 34px 0 38px; border-bottom: 1px solid var(--ink);
}
.hero-left { min-width: 0; display: flex; flex-direction: column; }
.hero-kicker {
  display: flex; align-items: center; gap: 10px; font-size: 12px; letter-spacing: 0.18em;
  color: var(--ink-2); font-weight: 700; margin-bottom: 16px;
}
.red-tick { width: 22px; height: 3px; background: var(--accent); display: inline-block; }
.hero h1 {
  font-family: var(--serif); font-size: clamp(38px, 4.8vw, 62px); line-height: 1.1;
  letter-spacing: 0.01em; margin: 0 0 14px; font-weight: bold;
}
.hero h1 em { font-style: normal; color: var(--accent); }
.hero-dek { font-size: 15.5px; line-height: 1.8; color: var(--ink-2); max-width: 500px; margin: 0 0 20px; }
.hero-cta-row { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; margin-bottom: 20px; }
.btn-ink {
  background: var(--ink); color: var(--paper-2); padding: 11px 24px; font-weight: 700; font-size: 13.5px;
  border-radius: var(--r); letter-spacing: 0.06em; border: 1px solid var(--ink);
}
.btn-ink:hover { background: #33302A; }
.btn-line {
  padding: 10px 20px; font-weight: 700; font-size: 13.5px; border: 1px solid var(--ink);
  border-radius: var(--r); background: transparent; color: var(--ink);
}
.btn-line:hover { border-color: var(--accent); color: var(--accent); }
.stat-stack { display: grid; grid-template-columns: repeat(3, 1fr); border-top: 2px solid var(--ink); }
.stat-cell { padding: 11px 10px 2px 0; display: flex; flex-direction: column; gap: 2px; border-right: 1px solid var(--line); padding-left: 12px; }
.stat-cell:first-child { padding-left: 0; }
.stat-cell:last-child { border-right: 0; }
.stat-cell b { font-family: var(--serif); font-size: 32px; line-height: 1; font-weight: bold; }
.stat-cell span { font-size: 11.5px; color: var(--muted); letter-spacing: 0.06em; }
a.stat-cell:hover b { color: var(--accent); }
.hero-toc { margin-top: 14px; border-top: 1px solid var(--line); padding-top: 10px; }
.hero-toc .toc-head { font-family: var(--serif); font-size: 15px; font-weight: bold; margin-bottom: 4px; }
.hero-toc .toc-list { list-style: none; margin: 0; padding: 0; }
.hero-toc .toc-list li { display: flex; align-items: baseline; gap: 10px; padding: 5px 0; border-bottom: 1px solid var(--line); }
.hero-toc .toc-list li:last-child { border-bottom: 0; }
.hero-toc .toc-no { font-family: var(--serif); font-style: italic; font-size: 18px; line-height: 1; color: var(--accent); min-width: 26px; }
.hero-toc .toc-title { font-size: 13px; font-weight: 700; display: inline; margin: 0; line-height: 1.45; }
.hero-toc .toc-title:hover { color: var(--accent); }
.hero-toc .toc-meta { font-size: 11.5px; color: var(--muted); display: inline; margin-left: 6px; }
.hero-toc .toc-meta b { color: var(--ink); }
.hero .cover-story { min-width: 0; }
.cs-label { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 9px 18px; border-bottom: 1px solid var(--line); font-size: 11px; font-weight: 700; letter-spacing: 0.12em; color: var(--muted); }
.cs-label a { color: var(--accent); letter-spacing: 0; }
.cs-label a:hover { text-decoration: underline; }

/* Section headers */
.sec-head {
  display: flex; justify-content: space-between; align-items: flex-end; gap: 20px;
  padding-bottom: 18px; border-bottom: 2px solid var(--ink); margin-bottom: 32px;
}
.sec-title-wrap { display: flex; align-items: baseline; gap: 16px; }
.sec-no { font-family: var(--mono); font-size: 13px; color: var(--accent); font-weight: bold; letter-spacing: 0.12em; }
.sec-head h2 { font-family: var(--serif); font-size: 34px; line-height: 1.2; margin: 0; font-weight: bold; letter-spacing: 0.02em; }
.sec-more { font-size: 14px; font-weight: 700; color: var(--accent); }
.sec-more:hover { text-decoration: underline; }
.sec-sub { font-size: 13px; color: var(--muted); }
.sec-links { display: flex; align-items: center; gap: 20px; font-size: 13px; font-weight: 700; }
.sec-links a:hover { color: var(--accent); }

/* Cover story */
.cover-story { display: flex; flex-direction: column; background: var(--paper-2); border: 1px solid var(--line); border-radius: var(--r); overflow: hidden; }
.cs-media { display: block; aspect-ratio: 16 / 9; overflow: hidden; position: relative; background: var(--paper-3); border-bottom: 1px solid var(--line); }
.cs-media img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform .5s ease; }
.cover-story:hover .cs-media img { transform: scale(1.025); }
.cs-body { padding: 18px 22px 16px; }
.cs-body h3 { font-size: 23px; line-height: 1.35; margin: 4px 0 8px; font-weight: 700; letter-spacing: -0.01em; }
.cs-body h3 a:hover { color: var(--accent); }
.cs-body p { margin: 0 0 12px; color: var(--ink-2); font-size: 14.5px; line-height: 1.75; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.cs-foot { display: flex; justify-content: space-between; align-items: center; gap: 16px; border-top: 1px solid var(--line); padding-top: 12px; flex-wrap: wrap; }
.feature-score { display: flex; align-items: baseline; gap: 8px; }
.feature-score b { font-family: var(--serif); font-size: 38px; line-height: 1; color: var(--accent); }
.feature-score span { font-size: 12px; color: var(--muted); }
.feature-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.btn-detail { font-size: 13px; font-weight: 700; padding: 10px 16px; border: 1px solid var(--ink); border-radius: var(--r); }
.btn-detail:hover { background: var(--ink); color: var(--paper-2); }
.btn-ext-outline { font-size: 13px; font-weight: 700; padding: 10px 16px; border: 1px solid var(--accent); color: var(--accent); border-radius: var(--r); }
.btn-ext-outline:hover { background: var(--accent); color: #fff; }

/* Cards & grids */
.home-sec { padding: 44px 0 84px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 32px 28px; }
.card {
  background: var(--paper-2); border: 1px solid var(--line); border-radius: var(--r);
  overflow: hidden; display: flex; flex-direction: column; transition: border-color .2s ease;
}
.card:hover { border-color: var(--ink); }
.media { display: block; aspect-ratio: 16 / 10; position: relative; overflow: hidden; background: var(--paper-3); border-bottom: 1px solid var(--line); }
.media img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform .45s ease; }
.card:hover .media img { transform: scale(1.04); }
.media-chip {
  position: absolute; right: 10px; bottom: 10px; z-index: 2;
  background: rgba(24, 23, 20, .82); color: #F8F4EC; font-family: var(--mono);
  font-size: 11px; padding: 2px 8px; border-radius: 3px; letter-spacing: 0.04em;
}
.card-body { padding: 20px 22px 18px; display: flex; flex-direction: column; flex: 1; }
.card-kicker { display: flex; justify-content: space-between; align-items: center; font-size: 11px; color: var(--muted); letter-spacing: 0.08em; margin-bottom: 10px; }
.card-kicker .mono { font-size: 10.5px; letter-spacing: 0.12em; }
.kicker-cat { display: inline-flex; align-items: center; gap: 6px; }
.cat-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--dot, var(--accent)); display: inline-block; flex: none; }
.cat-video { --dot: #4E5D70; }
.cat-game { --dot: #C93322; }
.cat-lab { --dot: #2E6A4D; }
.cat-art, .cat-image { --dot: #98661A; }
.cat-music { --dot: #7A5A8C; }
.cat-tool, .cat-creator { --dot: #2E6A4D; }
.cat-program, .cat-devtool { --dot: #98661A; }
.card-title { font-size: 19px; line-height: 1.45; margin: 0 0 10px; font-weight: 700; letter-spacing: -0.01em; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; min-height: 2.9em; }
.card-title a:hover { color: var(--accent); }
.card-sum { font-size: 13.5px; color: var(--muted); line-height: 1.75; margin: 0 0 16px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; min-height: 3.5em; }
.badges { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; margin-bottom: 16px; }
.badge { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ink-2); font-weight: 600; }
.badge i { width: 6px; height: 6px; border-radius: 50%; display: inline-block; }
.acc-play i { background: var(--green); }
.acc-watch i { background: var(--ochre); }
.acc-code i { background: var(--steel); }
.acc-unknown i { background: #999184; }
.badge.warn, .badge.danger { padding: 2px 8px; border-radius: 3px; font-size: 11.5px; font-weight: 600; }
.badge.warn { background: #F3E8D2; color: #8A5A14; }
.badge.danger { background: #F3E1DC; color: #973325; }
.card-foot { margin-top: auto; padding-top: 14px; border-top: 1px solid var(--line); display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.score-mini { display: flex; align-items: baseline; gap: 4px; }
.score-label { font-size: 11px; color: var(--muted); margin-right: 4px; }
.score-mini b { font-family: var(--serif); font-size: 24px; line-height: 1; color: var(--ink); }
.score-mini small { font-size: 11px; color: var(--muted); font-family: var(--mono); }
.card-links { display: flex; align-items: center; gap: 14px; font-size: 12.5px; font-weight: 700; }
.link-detail { color: var(--ink-2); padding: 4px 0; border-bottom: 1px solid transparent; }
.link-detail:hover { border-bottom-color: var(--ink); }
.link-ext { color: var(--accent); padding: 4px 0; white-space: nowrap; }
.link-ext:hover { color: var(--accent-dark); text-decoration: underline; }
.archive-card { background: #F0ECE3; }
.archive-card .media { filter: saturate(.55); }

/* 工具盒装 / 程序终端语义：与作品卡片做视觉区分 */
.card.g-tool { padding: 10px; background: var(--paper-2); }
.card.g-tool .media { border: 1px solid var(--line); border-radius: 2px; }
.card.g-tool .card-body { padding: 14px 8px 4px; }
.card.g-tool .card-foot { padding-top: 12px; }
.card.g-program { background: #1F1D19; border-color: #1F1D19; color: var(--paper); }
.card.g-program:hover { border-color: var(--ochre); }
.card.g-program .media { border-bottom-color: rgba(244,240,230,.12); }
.card.g-program .card-kicker { color: #A9A294; }
.card.g-program .card-kicker .mono { color: #C9C0AE; }
.card.g-program .card-title a:hover { color: #E0B15C; }
.card.g-program .card-sum { color: #B8B0A0; }
.card.g-program .badge { color: #E9E3D6; }
.card.g-program .badge.warn { background: #3A3223; color: #E0B15C; }
.card.g-program .badge.danger { background: #3A2420; color: #E8A79A; }
.card.g-program .card-foot { border-top-color: rgba(244,240,230,.16); }
.card.g-program .score-label, .card.g-program .score-mini small { color: #A9A294; }
.card.g-program .score-mini b { color: var(--paper); }
.card.g-program .link-detail { color: #E9E3D6; }
.card.g-program .link-detail:hover { border-bottom-color: #E9E3D6; }
.card.g-program .link-ext { color: #E0B15C; }
.card.g-program .link-ext:hover { color: #F0C87A; }
.card.g-program.archive-card { background: #26231D; }
.feature-card.g-tool { border-color: var(--ink); box-shadow: 5px 5px 0 var(--paper-3); }
.feature-card.g-tool .feature-media { border: 1px solid var(--line); border-right: 0; margin: 10px 0 10px 10px; }
.feature-card.g-tool .feature-body { padding: 24px 28px 22px; }
.feature-card.g-program { background: #1F1D19; border-color: #1F1D19; color: var(--paper); }
.feature-card.g-program .feature-media { border-right-color: rgba(244,240,230,.12); }
.feature-card.g-program .card-kicker { color: #A9A294; }
.feature-card.g-program .feature-body h3 a:hover { color: #E0B15C; }
.feature-card.g-program .feature-sum { color: #B8B0A0; }
.feature-card.g-program .badge { color: #E9E3D6; }
.feature-card.g-program .feature-foot { border-top-color: rgba(244,240,230,.16); }
.feature-card.g-program .btn-detail { border-color: #E9E3D6; color: #E9E3D6; }
.feature-card.g-program .btn-detail:hover { background: #E9E3D6; color: #1F1D19; }
.sim-grid .card-title { font-size: 17px; }

/* Bookplate fallback (纸面书票) */
.bookplate {
  position: absolute; inset: 0; display: flex; flex-direction: column; justify-content: space-between;
  padding: 18px 20px 16px; overflow: hidden; color: var(--ink-2);
}
.bookplate::before {
  content: ""; position: absolute; inset: 0; pointer-events: none; opacity: .45;
  background-image: radial-gradient(rgba(27, 26, 23, .18) 1px, transparent 1px); background-size: 12px 12px;
}
.tone-0 { background: linear-gradient(135deg, #EFE6D2 0%, #DECBA9 100%); }
.tone-1 { background: linear-gradient(135deg, #E5E8DC 0%, #C8D1BC 100%); }
.tone-2 { background: linear-gradient(135deg, #F1E3D7 0%, #E0C3AE 100%); }
.tone-3 { background: linear-gradient(135deg, #E5E6E8 0%, #C8CFD5 100%); }
/* 工具：低饱和冷纸色；程序：低饱和深色终端票 */
.tone-t0 { background: linear-gradient(135deg, #E6EAE4 0%, #C9D3C9 100%); }
.tone-t1 { background: linear-gradient(135deg, #E4E8EA 0%, #C6D0D6 100%); }
.tone-p0 { background: linear-gradient(135deg, #26241F 0%, #171612 100%); color: #E9E3D6; }
.tone-p1 { background: linear-gradient(135deg, #22262A 0%, #14171A 100%); color: #E2E6E9; }
.tone-p0::before, .tone-p1::before { background-image: radial-gradient(rgba(244,240,230,.16) 1px, transparent 1px); opacity: .5; }
.tone-p0 .bp-top, .tone-p0 .bp-bottom, .tone-p1 .bp-top, .tone-p1 .bp-bottom { color: rgba(233,227,214,.72); }
.tone-p0 .bp-ring, .tone-p1 .bp-ring { border-color: rgba(244,240,230,.3); color: #EDE7DA; box-shadow: inset 0 0 0 4px rgba(244,240,230,.08); background: rgba(244,240,230,.06); }
.bp-top, .bp-bottom { position: relative; z-index: 1; display: flex; justify-content: space-between; font-family: var(--mono); font-size: 10.5px; letter-spacing: 0.1em; color: rgba(27,26,23,.72); }
.bp-bottom { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.bp-center { position: relative; z-index: 1; display: flex; align-items: center; justify-content: center; }
.bp-ring {
  width: 76px; height: 76px; border: 1px solid rgba(27,26,23,.32); border-radius: 50%;
  display: flex; align-items: center; justify-content: center;
  font-family: "SimSun", serif; font-size: 38px; font-weight: bold; color: var(--ink);
  box-shadow: inset 0 0 0 4px rgba(255,252,246,.35); background: rgba(255,252,246,.22);
}
.bookplate-lg .bp-ring { width: 110px; height: 110px; font-size: 56px; }

/* Feature row */
.feature-card {
  display: grid; grid-template-columns: 1.15fr 1fr; background: var(--paper-2);
  border: 1px solid var(--line); border-radius: var(--r); overflow: hidden;
}
.feature-media { position: relative; min-height: 300px; overflow: hidden; background: var(--paper-3); border-right: 1px solid var(--line); }
.feature-media img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; display: block; }
.feature-media .bookplate { position: absolute; }
.feature-body { padding: 32px 34px 28px; display: flex; flex-direction: column; }
.feature-body h3 { font-size: 27px; line-height: 1.35; margin: 6px 0 14px; font-weight: 700; }
.feature-body h3 a:hover { color: var(--accent); }
.feature-sum { font-size: 14.5px; color: var(--ink-2); line-height: 1.85; margin: 0 0 18px; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
.feature-foot { margin-top: auto; padding-top: 18px; border-top: 1px solid var(--line); display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }

/* Group pages */
.group-page { padding: 52px 0 96px; }
.group-hero { padding-bottom: 32px; margin-bottom: 28px; border-bottom: 1px solid var(--ink); }
.group-kicker { font-size: 12px; color: var(--accent); font-weight: bold; letter-spacing: 0.16em; margin-bottom: 14px; }
.group-hero-row { display: flex; justify-content: space-between; align-items: flex-end; gap: 24px; }
.group-hero h1 { font-family: var(--serif); font-size: clamp(38px, 5vw, 58px); line-height: 1.15; margin: 0; font-weight: bold; }
.group-total { display: flex; align-items: baseline; gap: 8px; }
.group-total b { font-family: var(--serif); font-size: 48px; line-height: 1; color: var(--accent); }
.group-total span { font-size: 13px; color: var(--muted); }
.group-intro { font-size: 15.5px; color: var(--ink-2); max-width: 780px; margin: 20px 0 0; line-height: 1.85; }
.cat-bar {
  display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 18px; padding-bottom: 4px;
}
.cat-link {
  padding: 9px 18px; border: 1px solid var(--line); border-radius: 999px;
  font-size: 13.5px; font-weight: 700; color: var(--ink-2); background: var(--paper-2); white-space: nowrap;
}
.cat-link small { font-family: var(--mono); font-weight: normal; color: var(--muted); margin-left: 4px; font-size: 11.5px; }
.cat-link:hover { border-color: var(--ink); }
.cat-link.on { background: var(--accent); border-color: var(--accent); color: #FFF8F0; }
.cat-link.on small { color: rgba(255,248,240,.85); }
.access-legend {
  display: flex; flex-wrap: wrap; align-items: center; gap: 14px 22px;
  padding: 12px 0 22px; margin-bottom: 28px; border-bottom: 1px solid var(--line);
}
.legend-title { font-size: 11.5px; font-weight: 700; color: var(--muted); letter-spacing: 0.14em; margin-right: 4px; }
.lead-wrap { margin-bottom: 32px; }
.empty-note { padding: 40px 0; color: var(--muted); }

/* Vault */
.vault { margin-top: 72px; border-top: 2px solid var(--ink); padding-top: 20px; }
.vault summary { cursor: pointer; list-style: none; display: flex; justify-content: space-between; align-items: baseline; gap: 16px; flex-wrap: wrap; padding: 6px 0 12px; }
.vault summary::-webkit-details-marker { display: none; }
.vault summary::before { content: "＋ "; color: var(--accent); font-family: var(--mono); }
.vault[open] summary::before { content: "－ "; }
.vault-title { font-family: var(--serif); font-size: 24px; font-weight: bold; }
.vault-count { font-size: 12.5px; color: var(--muted); }
/* Tools band & about */
.tools-band { border-top: 1px solid var(--line); padding-top: 56px; }
.about-band { display: grid; grid-template-columns: 1fr; gap: 0; border-top: 1px solid var(--line); padding-top: 48px; }
.about-col h2 { font-family: var(--serif); font-size: 24px; margin: 0 0 16px; }
.muted-note { font-size: 13px; color: var(--muted); line-height: 1.85; }

/* Details (:target switch, zero JS) */
.details-wrap { padding: 44px 0 96px; }
.detail-view { display: none; scroll-margin-top: 24px; }
.detail-view:target { display: block; }
/* 详情索引位于全部详情视图之后：命中任一 :target 即用相邻兄弟选择器隐藏索引（不依赖 :has） */
.detail-view:target ~ .detail-index { display: none; }
.crumbs { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 13px; color: var(--muted); margin-bottom: 28px; }
.crumbs a { color: var(--ink-2); font-weight: 700; }
.crumbs a:hover { color: var(--accent); }
.d-head { max-width: 900px; margin-bottom: 28px; }
.d-kicker { display: flex; align-items: center; gap: 10px; font-size: 12.5px; letter-spacing: 0.12em; color: var(--accent); font-weight: 700; margin-bottom: 14px; }
.d-kicker .dot-sep { color: var(--muted); }
.d-head h1 { font-family: var(--serif); font-size: clamp(30px, 4.2vw, 50px); line-height: 1.2; margin: 0 0 12px; font-weight: bold; }
.d-orig-title { font-size: 15px; color: var(--muted); margin: 0 0 12px; }
.d-byline { font-size: 13.5px; color: var(--ink-2); display: flex; flex-wrap: wrap; gap: 10px; margin: 0; }
.d-byline b { font-weight: 700; }
.d-media { aspect-ratio: 16 / 10; width: 100%; position: relative; overflow: hidden; background: var(--paper-3); border: 1px solid var(--line); border-radius: var(--r); margin-bottom: 36px; }
.d-media img { width: 100%; height: 100%; object-fit: cover; display: block; }
.d-media .bookplate .bp-ring { width: 120px; height: 120px; font-size: 60px; }
.d-top-grid { display: grid; grid-template-columns: minmax(0, 1fr) 340px; gap: 48px; align-items: start; }
.d-block { margin-bottom: 40px; }
.d-block h2 { font-family: var(--serif); font-size: 24px; margin: 0 0 16px; padding-bottom: 10px; border-bottom: 1px solid var(--line); }
.d-lead { font-size: 17px; line-height: 1.95; color: var(--ink); margin: 0 0 16px; }
.d-orig-sum { font-size: 14px; line-height: 1.85; color: var(--muted); padding: 16px 20px; background: var(--paper-2); border-left: 2px solid var(--line); margin: 0; word-break: break-word; }
.access-box { background: var(--paper-2); border: 1px solid var(--line); border-radius: var(--r); padding: 22px 24px; }
.access-box .badges { margin-bottom: 10px; }
.access-box p { margin: 0; font-size: 15px; line-height: 1.85; color: var(--ink-2); }
.demo-box { margin-top: 16px; padding: 18px 22px; border: 1px dashed var(--line); border-radius: var(--r); }
.demo-box h3 { font-size: 14px; margin: 0 0 10px; }
.demo-box ul { margin: 0 0 10px; padding-left: 18px; font-size: 13.5px; }
.demo-box a { color: var(--accent); word-break: break-all; }
.tags { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.tag { padding: 5px 12px; border: 1px solid var(--line); background: var(--paper-2); border-radius: 999px; font-size: 12.5px; color: var(--ink-2); }
.tag-soft { background: transparent; border-style: dashed; color: var(--muted); }
.notice-block p { font-size: 14px; color: var(--ink-2); margin: 0 0 8px; word-break: break-word; }

.d-aside {
  background: var(--paper-2); border: 1px solid var(--line); border-top: 3px solid var(--ink);
  border-radius: var(--r); padding: 26px 26px 28px; position: sticky; top: 24px;
}
.panel-label { font-family: var(--mono); font-size: 11px; letter-spacing: 0.14em; color: var(--muted); margin-bottom: 10px; }
.score-big { display: flex; align-items: baseline; gap: 10px; margin-bottom: 12px; }
.score-big b { font-family: var(--serif); font-size: 68px; line-height: 1; color: var(--ink); }
.score-big small { font-family: var(--mono); font-size: 15px; color: var(--muted); }
.ticks { display: flex; gap: 4px; margin-bottom: 12px; }
.ticks i { flex: 1; height: 8px; background: var(--paper-3); border-radius: 1px; }
.ticks i.on { background: var(--accent); }
.aside-cta-wrap { margin-bottom: 18px; }
.aside-cta-wrap .cta-primary { margin-bottom: 0; }
.fact-list { margin: 0; }
.fact-list > div { display: flex; justify-content: space-between; gap: 14px; padding: 9px 0; border-bottom: 1px dashed var(--line); font-size: 13px; }
.fact-list dt { color: var(--muted); flex-shrink: 0; }
.fact-list dd { margin: 0; font-weight: 600; text-align: right; }
.fact-list dd.wrap-dd { word-break: break-all; max-width: 200px; }
.cta-primary {
  display: block; background: var(--accent); color: #FFF8F0; text-align: center;
  font-weight: 700; font-size: 14.5px; padding: 15px 16px; border-radius: var(--r); line-height: 1.5;
}
.cta-primary:hover { background: var(--accent-dark); }
.cta-note { font-size: 11.5px; color: var(--muted); line-height: 1.7; margin: 12px 0 0; }

.sim-section { margin-top: 72px; padding-top: 8px; }
.sim-grid .card-title { font-size: 16px; min-height: 2.9em; }
.sim-grid .card-body { padding: 14px 16px 14px; }
.sim-grid .card-foot { flex-direction: column; align-items: flex-start; gap: 8px; }
.sim-grid .card-links { width: 100%; justify-content: space-between; gap: 8px; }

/* Index view */
.idx-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 36px; margin-top: 36px; }
.idx-block h3 { font-family: var(--serif); font-size: 21px; margin: 0 0 12px; padding-bottom: 10px; border-bottom: 2px solid var(--ink); }
.idx-block h3 a:hover { color: var(--accent); }
.idx-list { list-style: none; margin: 0; padding: 0; }
.idx-list li { padding: 9px 0; border-bottom: 1px solid var(--line); display: flex; flex-direction: column; gap: 2px; }
.idx-list li a { font-size: 14px; font-weight: 700; line-height: 1.5; }
.idx-list li a:hover { color: var(--accent); }
.idx-meta { font-size: 11.5px; color: var(--muted); }

/* Footer */
.site-footer { border-top: 2px solid var(--ink); padding: 36px 0 48px; background: #ECE7DB; margin-top: 40px; }
.foot-grid { display: block; }
.foot-brand { font-family: var(--serif); font-size: 22px; font-weight: bold; margin-bottom: 10px; }
.site-footer p { font-size: 12.5px; color: var(--ink-2); margin: 0 0 6px; line-height: 1.8; }

@media (max-width: 1024px) {
  .wrap { width: calc(100% - 40px); }
  .grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 24px; }
  .hero { grid-template-columns: 1fr; gap: 28px; padding: 32px 0 34px; }
  .d-top-grid { grid-template-columns: minmax(0, 1fr) 300px; gap: 32px; }
  .idx-grid { grid-template-columns: repeat(2, 1fr); }
}

@media (max-width: 760px) {
  body { font-size: 14.5px; }
  .wrap { width: calc(100% - 32px); }
  .mast-top { font-size: 10px; letter-spacing: 0.06em; padding: 8px 0; }
  .mast-top span:last-child { display: none; }
  .mast-main { flex-direction: column; align-items: stretch; gap: 16px; padding: 16px 0 0; }
  .seal { width: 34px; height: 34px; font-size: 20px; line-height: 34px; }
  .brand { gap: 10px; }
  .brand-text { font-size: 27px; }
  .brand-sub { font-size: 11px; padding-left: 10px; }
  .mast-right { flex-direction: column; align-items: stretch; gap: 10px; }
  .site-nav { gap: 4px; justify-content: space-between; border-top: 1px solid var(--line); padding-top: 10px; }
  .parent-site { align-self: flex-start; }
  .site-nav a { padding: 8px 10px; font-size: 14px; }
  .hero { padding: 34px 0 32px; gap: 28px; }
  .hero-kicker { font-size: 11px; margin-bottom: 16px; letter-spacing: 0.12em; }
  .hero h1 { font-size: 40px; line-height: 1.14; margin-bottom: 18px; }
  .hero-dek { font-size: 15px; line-height: 1.8; margin-bottom: 24px; }
  .hero-cta-row { gap: 10px; margin-bottom: 18px; }
  .btn-ink, .btn-line { padding: 11px 18px; font-size: 13px; }
  .stat-cell b { font-size: 28px; }
  .stat-cell span { font-size: 11px; }
  .hero-toc .toc-list li { padding: 6px 0; gap: 10px; }
  .hero-toc .toc-no { font-size: 17px; min-width: 24px; }
  .hero-toc .toc-title { font-size: 13px; }

  .sec-head { flex-direction: column; align-items: flex-start; gap: 10px; margin-bottom: 22px; padding-bottom: 14px; }
  .sec-head h2 { font-size: 27px; }
  .sec-links { flex-wrap: wrap; gap: 12px 18px; }
  .cs-body { padding: 16px 18px 16px; }
  .cs-body h3 { font-size: 21px; }
  .cs-body p { font-size: 14px; -webkit-line-clamp: 3; }
  .cs-foot { flex-direction: column; align-items: flex-start; gap: 12px; }
  .home-sec { padding: 36px 0 56px; }

  /* 手机端信息密度重组：封面比例更紧凑，卡片元信息收拢 */
  .grid-3 { grid-template-columns: 1fr; gap: 20px; }
  .card-body { padding: 16px 18px 14px; }
  .card.g-tool { padding: 10px; }
  .card.g-tool .card-body { padding: 14px 8px 4px; }
  .card-title, .sim-grid .card-title { font-size: 18px; min-height: 0; margin-bottom: 8px; }
  .card-sum { font-size: 13px; min-height: 0; -webkit-line-clamp: 2; margin-bottom: 12px; }
  .badges { margin-bottom: 10px; gap: 6px 12px; }
  .card-foot { flex-direction: row; align-items: center; padding-top: 12px; }
  .sim-grid .card-foot { flex-direction: row; align-items: center; }
  .card-links { gap: 12px; }
  .link-ext { font-size: 12px; }

  .group-page { padding: 30px 0 60px; }
  .group-hero { padding-bottom: 22px; margin-bottom: 20px; }
  .group-hero h1 { font-size: 32px; }
  .group-total b { font-size: 34px; }
  .group-intro { font-size: 14px; margin-top: 14px; }
  .cat-bar {
    flex-wrap: nowrap; overflow-x: auto; margin-left: -16px; margin-right: -16px;
    padding: 0 16px 12px; -webkit-overflow-scrolling: touch; scrollbar-width: none;
  }
  .cat-bar::-webkit-scrollbar { display: none; }
  .cat-link { padding: 8px 15px; font-size: 13px; }
  .access-legend { gap: 8px 14px; margin-bottom: 20px; padding-bottom: 16px; }
  .legend-title { width: 100%; }
  .feature-card { grid-template-columns: 1fr; }
  .feature-media { min-height: 0; aspect-ratio: 16 / 10; border-right: 0; border-bottom: 1px solid var(--line); }
  .feature-body { padding: 20px 20px 18px; }
  .feature-body h3 { font-size: 21px; }
  .feature-foot { flex-direction: column; align-items: flex-start; gap: 12px; }
  .vault { margin-top: 48px; }
  .about-band, .foot-grid, .idx-grid { grid-template-columns: 1fr; gap: 26px; }
  .about-band { gap: 32px; padding-top: 34px; }

  /* 详情页手机布局：封面 -> 精简分数与 CTA -> 事实速览 -> 正文 */
  .details-wrap { padding: 26px 0 60px; }
  .crumbs { font-size: 12px; margin-bottom: 18px; }
  .d-head { margin-bottom: 20px; }
  .d-head h1 { font-size: 27px; line-height: 1.28; margin-bottom: 8px; }
  .d-orig-title { font-size: 13px; margin-bottom: 8px; display: -webkit-box; -webkit-line-clamp: 1; -webkit-box-orient: vertical; overflow: hidden; }
  .d-byline { font-size: 12px; }
  .d-media { aspect-ratio: 16 / 10; margin-bottom: 0; }
  .d-top-grid { display: flex; flex-direction: column; gap: 0; }
  .d-left-col { display: contents; }
  .d-media { order: 1; }
  .d-aside { order: 2; position: static; width: 100%; margin: 14px 0 28px; padding: 18px; display: grid; grid-template-columns: 1fr 1.25fr; gap: 14px 18px; align-items: center; }
  .score-panel { margin: 0; padding-right: 14px; border-right: 1px solid var(--line); }
  .panel-label { font-size: 10px; margin-bottom: 4px; }
  .score-big { margin-bottom: 8px; }
  .score-big b { font-size: 42px; }
  .score-big small { font-size: 12px; }
  .ticks { gap: 3px; margin-bottom: 0; }
  .ticks i { height: 5px; }
  .aside-cta-wrap .cta-primary { padding: 12px 10px; font-size: 12.5px; }
  .aside-cta-wrap .cta-note { font-size: 10px; margin-top: 6px; line-height: 1.5; }
  .aside-cta-wrap { margin: 0; }
  .fact-list { grid-column: 1 / -1; margin: 0; padding-top: 8px; border-top: 1px solid var(--line); display: grid; grid-template-columns: 1fr 1fr; column-gap: 18px; }
  .fact-list > div { font-size: 11.5px; padding: 6px 0; }
  .fact-list > div:nth-child(3) { display: none; }
  .d-main { order: 3; width: 100%; }
  .d-lead { font-size: 15.5px; line-height: 1.9; }
  .access-box { padding: 18px; }
  .sim-section { margin-top: 48px; }
  .site-footer { padding: 28px 0 36px; }
}
"""


def parse_parent_site(argv: list) -> str:
    if "--no-parent-site" in argv:
        return ""
    for i, a in enumerate(argv):
        if a == "--parent-site":
            if i + 1 >= len(argv):
                raise SystemExit("--parent-site 需要一个地址；传空字符串或使用 --no-parent-site 可关闭父站入口")
            return argv[i + 1].strip()
        if a.startswith("--parent-site="):
            return a.split("=", 1)[1].strip()
    return DEFAULT_PARENT_SITE


def main():
    global PARENT_SITE_HREF
    fetch_covers = "--fetch-covers" in sys.argv[1:]
    PARENT_SITE_HREF = parse_parent_site(sys.argv[1:])
    with open(DATA_PATH, encoding="utf-8") as f:
        items_raw = json.load(f)
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    candidates = publish_candidates(items_raw)
    cache = load_cover_cache()
    cached_covers = {}
    for rec in cache.get("filled") or []:
        rid, rcover = rec.get("id"), rec.get("cover")
        if rid and rcover:
            cached_covers[rid] = norm_https(str(rcover).strip())
    hydrated = 0
    for it in candidates:
        if not (it.get("cover") or "").strip() and it.get("id") in cached_covers:
            it["cover"] = cached_covers[it["id"]]
            hydrated += 1

    fetch_errors = {}
    if fetch_covers:
        if hydrated:
            with open(DATA_PATH, "w", encoding="utf-8") as f:
                json.dump(items_raw, f, ensure_ascii=False, indent=1)
        _dirty, filled_new, fetch_errors = fetch_missing_covers(items_raw)
        checked = validate_covers(items_raw)
        merged = list(cache.get("filled") or [])
        seen = {(x.get("id"), x.get("cover")) for x in merged}
        for x in filled_new:
            if (x.get("id"), x.get("cover")) not in seen:
                merged.append(x)
                seen.add((x.get("id"), x.get("cover")))
        cache = {
            "generated_at": now_str,
            "checked": checked,
            "filled": merged,
            "last_fetch_errors": fetch_errors,
        }
        save_cover_cache(cache)
        mode = "fetch"
        cache_generated_at = now_str
    else:
        checked = cache.get("checked") or {}
        mode = "cache" if checked else "none"
        cache_generated_at = cache.get("generated_at") or ""
        fetch_errors = cache.get("last_fetch_errors") or {}

    # 依据缓存判断封面状态：只有缓存明确判定不可达时才排除视频 / 回退非视频；未校验一律保留
    excluded, excluded_records, fallback_records, unverified_ids, cover_overrides = {}, [], [], [], {}
    status_counts = {"ok": 0, "unverified": 0, "failed": 0, "missing": 0}
    video_total = video_ok = video_unverified = 0
    for it in candidates:
        cover, st, reason = cover_state(it, checked)
        status_counts[st] += 1
        is_vid = is_video_item(it)
        if is_vid:
            video_total += 1
            if st == "ok":
                video_ok += 1
            elif st == "unverified":
                video_unverified += 1
        if st == "unverified":
            unverified_ids.append(it["id"])
        if is_vid and st in ("missing", "failed"):
            why = "视频类无封面" if st == "missing" else f"封面不可达：{reason}"
            excluded[it["id"]] = why
            excluded_records.append({
                "id": it["id"], "source": it.get("source"), "url": it.get("url"),
                "title": (it.get("llm") or {}).get("title_zh") or it.get("title"),
                "reason": why,
            })
        elif not is_vid and st == "failed":
            cover_overrides[it["id"]] = ""
            fallback_records.append({
                "id": it["id"], "cover": cover, "reason": reason, "action": "改用书票兜底，条目保留",
            })

    filled = list(cache.get("filled") or [])
    notes = {
        "fetch": "显式 --fetch-covers：已联网补取并校验封面，结果写入 data/cover_cache.json 与 data/items.json。",
        "cache": "普通构建：只读 data/cover_cache.json，未联网；未出现在缓存中的封面标记为未校验并保留条目。",
        "none": "未校验：未找到封面校验缓存，保留全部条目与已有封面（含视频），不做排除；确实无封面的条目使用书票兜底。",
    }
    report = {
        "generated_at": now_str,
        "mode": mode,
        "cache_generated_at": cache_generated_at,
        "policy": "status=pending_review 且 llm.relevant=True 且 category_group∈{作品,工具}；视频类（B 站来源或主分类为视频）必须有真实可达封面，否则排除并记录原因；非视频封面不可达时回退书票。",
        "note": notes[mode],
        "candidate_total": len(candidates),
        "cover_status_counts": status_counts,
        "video_candidate_count": video_total,
        "video_verified_count": video_ok,
        "video_unverified_count": video_unverified,
        "video_excluded_count": len(excluded_records),
        "video_published_count": video_total - len(excluded_records),
        "excluded_from_listing": excluded_records,
        "non_video_fallback_bookplate": fallback_records,
        "unverified_count": len(unverified_ids),
        "unverified_ids": unverified_ids,
        "filled_total": len(filled),
        "filled": filled,
        "fetch_errors": fetch_errors,
    }
    with open(COVER_REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    now = time.time()
    published_raw = [it for it in candidates if it.get("id") not in excluded]
    entries = [build_entry(it, now=now, cover_override=cover_overrides.get(it.get("id"))) for it in published_raw]
    validate_category_slugs(entries)
    for e in entries:
        e["listed_sort"] = rank_key(e)
    listed_sorted = sorted([e for e in entries if e["listed"]], key=rank_key)
    vault_sorted = sorted([e for e in entries if not e["listed"]], key=lambda e: (-e["fun"], -e["engagement"]))
    ordered = listed_sorted + vault_sorted

    # 快照日期取数据里的最大 collected_at 日期，不伪造当前抓取时间
    snap_dates = [str(it.get("collected_at") or "")[:10] for it in items_raw if it.get("collected_at")]
    snapshot = max(snap_dates) if snap_dates else time.strftime("%Y-%m-%d")

    os.makedirs(os.path.join(SITE_DIR, "assets"), exist_ok=True)

    files = {
        "index.html": home_page(ordered, snapshot),
        "works.html": group_page("作品", None, ordered, snapshot, ordered),
        "tools.html": group_page("工具", None, ordered, snapshot, ordered),
        "details.html": details_page(ordered, snapshot),
    }
    for group, gkey in (("作品", "works"), ("工具", "tools")):
        for cat, _href, _cnt in group_cats(ordered, group):
            slug = slug_for(cat)
            name = f"{gkey}-{slug}.html"
            if name in files:
                raise ValueError(f"分类页面文件名重复：{name}（分类：{cat}）")
            files[name] = group_page(group, cat, ordered, snapshot, ordered)

    expected = set(files) | {"assets/style.css"}
    for dirpath, _dirnames, filenames in os.walk(SITE_DIR):
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, SITE_DIR).replace("\\", "/")
            if rel not in expected:
                os.remove(full)

    with open(os.path.join(SITE_DIR, "assets", "style.css"), "w", encoding="utf-8") as f:
        f.write(CSS)
    for name, content in files.items():
        with open(os.path.join(SITE_DIR, name), "w", encoding="utf-8") as f:
            f.write(content)

    total_size = sum(os.path.getsize(os.path.join(SITE_DIR, n)) for n in files) + os.path.getsize(os.path.join(SITE_DIR, "assets", "style.css"))
    print(f"[build] 模式={mode} 输出 {len(files) + 1} 个文件到 {SITE_DIR}，总大小 {total_size / 1024:.1f} KiB；父站入口={PARENT_SITE_HREF or '关闭'}")
    print(f"[build] 在展 {sum(1 for e in entries if e['listed'])} 件，封存 {sum(1 for e in entries if not e['listed'])} 件；封面校验 ok={status_counts['ok']} 未校验={status_counts['unverified']} 失败={status_counts['failed']} 缺失={status_counts['missing']}；视频排除 {len(excluded_records)} 件；非视频回退书票 {len(fallback_records)} 件")


if __name__ == "__main__":
    main()
