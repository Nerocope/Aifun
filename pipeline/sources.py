"""数据源适配器。每个适配器返回 (items, notes)；notes 记录部分失败原因。"""
import json, os, re, time, urllib.parse, urllib.request, urllib.error
import xml.etree.ElementTree as ET

from freshness import norm_ts

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


def http_get(url, headers=None, timeout=20, retries=2, backoff=1.5):
    """带重试的 GET。失败抛出最后一次异常。"""
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={**UA, **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (412, 429, 500, 502, 503, 504) and i < retries:
                time.sleep(backoff * (i + 1) * 2)
                continue
            raise
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(backoff * (i + 1))
                continue
            raise
    raise last


def http_json(url, headers=None, timeout=20, retries=2):
    return json.loads(http_get(url, headers, timeout, retries))


def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s or "")).strip()


# ---------------- GitHub ----------------
GH_QUERY_POOL = [
    '"built by ai" in:description game OR toy OR weird OR surreal stars:>2',
    '"vibe coded" in:description game OR toy OR weird stars:>3',
    '"made by claude" in:description game OR toy OR experiment stars:>3',
    '"ai generated" in:description weird OR absurd OR surreal stars:>2',
    '"built by ai" in:description experiment OR interactive OR simulator stars:>2',
    '"made by ai" in:description game OR toy stars:>2',
]


def fetch_github():
    token = os.environ.get("GH_TOKEN", "")
    hdr = {"Accept": "application/vnd.github+json"}
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    # 配额控制在约 20 条/次（原先 60 条）；查询词按小时轮转，覆盖游戏/艺术/音乐/实验等类型
    seed = int(time.time() // 3600)
    start = (seed * 2) % len(GH_QUERY_POOL)
    queries = [GH_QUERY_POOL[(start + i) % len(GH_QUERY_POOL)] for i in range(2)]
    items, seen, notes = [], set(), []
    for q in queries:
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
            {"q": q, "sort": "stars", "order": "desc", "per_page": 10})
        try:
            data = http_json(url, hdr, timeout=25)
        except Exception as e:
            notes.append(f"query {q!r} 失败: {type(e).__name__} {getattr(e, 'code', '')}")
            continue
        for r in data.get("items", []):
            if r["full_name"] in seen:
                continue
            seen.add(r["full_name"])
            items.append({
                "source": "github", "source_id": r["full_name"], "url": r["html_url"],
                "title": r["name"], "author": r["owner"]["login"],
                "timestamps": {"created_at": norm_ts(r.get("created_at")),
                               "pushed_at": norm_ts(r.get("pushed_at")),
                               "age_basis": "created_at"},
                "summary": (r.get("description") or "")[:400],
                "cover": "", "stats": {"stars": r["stargazers_count"], "forks": r["forks_count"], "lang": r.get("language")},
                "extra": {"topics": r.get("topics", [])[:8]},
            })
        time.sleep(1.5)
    return items[:20], notes


# ---------------- 魔搭 ModelScope 创空间 ----------------
CREATIVE_SLUG_RE = re.compile(
    r"art|paint|draw|pixel|music|song|sing|game|story|comic|anime|anim|video|3d|toy|play|dream|photo|"
    r"camera|portrait|style|design|poster|logo|avatar|world|novel|poem|dance|voice|film|movie|sketch|"
    r"craft|canvas|magic|fun|meme|emoji|game|rpg|puzzle|card|blind|box|pet|character|demo|lab|effect|"
    r"filter|tarot|mbti|roast|joke|lucky|random|generator|quiz|fortune|wand|trick|prank|sandbox|playground", re.I)


def fetch_modelscope():
    """来源：sitemap-studios.xml 发现创空间，优先实验/互动/艺术类，逐个调公开详情 API 取描述/封面。"""
    import random
    notes = []
    sm = http_get("https://www.modelscope.cn/sitemap-studios.xml", timeout=25)
    urls = re.findall(r"<loc>([^<]+)</loc>", sm)
    slugs = [u.split("/studios/", 1)[1] for u in urls if "/studios/" in u]
    if not slugs:
        raise RuntimeError("sitemap 未解析到创空间 URL")
    # 向荒诞、超现实、互动、怪东西倾斜：先挑怪趣味关键词，再补创作类，排除纯模型/文生图/语音工具
    weird_re = re.compile(
        r"toy|play|game|dream|world|story|meme|tarot|mbti|roast|joke|lucky|random|generator|quiz|"
        r"fortune|puzzle|card|blind|pet|character|rpg|sandbox|playground|magic|wand|trick|prank|"
        r"maze|ghost|alien|monster|weird|strange|absurd|surreal|silly|cat|dog|emoji|waifu|astro|"
        r"horoscope|dice|wheel|slot|poem|rap|comic|anime|pixel|art|paint|draw|music|song|sing", re.I)
    exclude_re = re.compile(r"voice|tts|asr|speech|sovits|cosyvoice|vits|whisper|ocr|translate|caption|"
                            r"segmentation|detect|classification|embedding|upscal|matting|flux|sdxl|sana|"
                            r"krea|lora|turbo|qwen-image|animate|wan2|h3|image-gen|text-to-image|文生图", re.I)
    exp = [s for s in slugs if weird_re.search(s) and not exclude_re.search(s)]
    creative = [s for s in slugs if s not in exp and CREATIVE_SLUG_RE.search(s) and not exclude_re.search(s)]
    seed = int(time.time() // 3600)
    rng = random.Random(seed)
    rng.shuffle(exp)
    rng.shuffle(creative)
    picked = (exp[:25] + creative[:20])[:45]
    creative = exp + creative
    items = []
    for slug in picked:
        if len(items) >= 30:
            break
        try:
            d = http_json(f"https://modelscope.cn/api/v1/studio/{slug}", timeout=20, retries=1)
        except Exception as e:
            notes.append(f"{slug}: {type(e).__name__} {getattr(e, 'code', '')}")
            continue
        data = d.get("Data") or {}
        if not data or data.get("Status") not in ("Running", "Deployed"):
            continue
        ns, name = slug.split("/", 1)
        title = data.get("ChineseName") or data.get("Name") or name
        desc = (data.get("Description") or "").strip()
        items.append({
            "source": "modelscope", "source_id": slug, "url": f"https://www.modelscope.cn/studios/{slug}",
            "title": title, "author": data.get("CreatedBy") or ns,
            "timestamps": {"created_at": norm_ts(data.get("CreatedTime")),
                           "updated_at": norm_ts(data.get("LastUpdatedTime")),
                           "age_basis": "updated_at"},
            "summary": desc[:400],
            "cover": data.get("CoverImage") or "",
            "stats": {"stars": data.get("Stars"), "visits": data.get("Visits")},
            "extra": {"tags": (data.get("Tags") or [])[:8], "status": data.get("Status"), "ns": ns,
                      "creative_pick": slug in creative},
        })
        time.sleep(0.3)
    if not items and notes:
        raise RuntimeError("全部创空间详情获取失败: " + "; ".join(notes[:3]))
    return items, notes


# ---------------- B 站（盯 AI 创作者 + 视频分区多关键词） ----------------
# 来自「B站AI创造公开赛」及 AI 短片/动画/MV 检索到的创作者（mid, 昵称），约 30 个
BILI_CREATORS = [
    (2127536970, "只是沐齐而已"),
    (388214644, "学家多酒"),
    (11684964, "丙烯菌"),
    (3690999140323293, "Claude大小姐在B站"),
    (33136350, "摇铃BELL"),
    (1439869603, "好好坏人卡"),
    (10664002, "颓废的吉米"),
    (49766729, "AIGC特异点"),
    (3747605242711518, "阿萨v那彬彬S"),
    (443126068, "浅核Lco"),
    # 扩源新增：AI 短片 / AI 动画 / AI MV 创作者
    (1924115277, "抽乐个大象"),
    (22451991, "夜阑煎茶"),
    (496413617, "闪电飞船"),
    (179264824, "音乐老友"),
    (384576131, "可口的红糖"),
    (80230166, "胡搞瞎搞MessAround"),
    (2066911559, "编导爱德华"),
    (8600611, "疯四娘"),
    (474213246, "王与也行"),
    (3546894057868162, "青时晚"),
    (7098437, "天天吃八碗"),
    (403324095, "妙手回春杨某人"),
    (3707028432226554, "立志成为恶兽"),
    (7799326, "SillyZ_Official"),
    (227630073, "毕检索"),
    (33114953, "KG-Area21"),
    (233474257, "是蒋先生哇"),
    (1754192699, "爱神北海"),
    (39833267, "AI破界实验室"),
    (435925684, "AI画画的Eason"),
    (94851185, "梦到一句说一句"),
    (2091430705, "RageMaster"),
]

BILI_VIDEO_KEYWORDS = [
    "AI短片", "AI动画", "AI MV", "AI电影", "可灵AI", "即梦AI", "Vidu AI", "Sora AI",
    "AI生成动画", "AI生成短片", "AI动画短片", "AI微电影", "AI奇幻短片", "AI科幻短片",
    "AI治愈短片", "AI恐怖短片", "可灵短片", "即梦短片", "Sora2", "AI影视",
]
# 分区过滤：动画/游戏/鬼畜/影视/科技（B 站搜索 tids）
BILI_ZONES = [("动画", "1"), ("游戏", "4"), ("科技", "188"), ("鬼畜", "119"), ("影视", "181")]

BILI_BAD = re.compile(
    r"教程|教学|课程|保姆|零基础|入门|合集|全\d+集|付费|训练营|引流|涨粉|变现|接单|安装包|"
    r"测评|评测|盘点|对比|对决|模型对比|行业|解读|科普|资讯|新闻|快讯|发布会|发布！|访谈|讲座|直播|"
    r"reaction|看自己|反应|广告|推广|商业合作|工作流|提示词|工具推荐|软件|插件|怎么|如何|"
    r"大模型|融资|估值|开源|评测")
BILI_AI_VIDEO = re.compile(
    r"可灵|即梦|vidu|sora|runway|pika|海螺|清影|veo|拍我|AIMV|AI\s*MV|AI短片|AI动画|AI电影|AI微电影|"
    r"AI\s*生成的?(视频|动画|短片|电影|画面|影像)|AI\s*(制作|做|创作|拍摄)的?(短片|动画|电影|MV|视频|微电影)", re.I)


def _bili_duration_sec(s):
    try:
        parts = [int(x) for x in str(s).split(":")]
        sec = 0
        for p in parts:
            sec = sec * 60 + p
        return sec
    except Exception:
        return 0


def _bili_item(v, mid=None):
    bvid = v.get("bvid")
    pic = v.get("pic") or ""
    if pic.startswith("//"):
        pic = "https:" + pic
    return {
        "source": "bilibili", "source_id": bvid, "url": f"https://www.bilibili.com/video/{bvid}",
        "title": strip_html(v.get("title")), "author": v.get("author", ""),
        "timestamps": {"pubdate": norm_ts(v.get("pubdate")), "age_basis": "pubdate"},
        "summary": strip_html(v.get("description"))[:400],
        "cover": pic,
        "stats": {"play": v.get("play"), "like": v.get("like"), "danmaku": v.get("video_review")},
        "extra": {"duration": v.get("duration"), "tag": v.get("tag", "")[:200],
                  "mid": mid or v.get("mid"), "zone": v.get("tname", "")},
    }


def fetch_bilibili():
    """两条线：① 约 30 个 AI 创作者按昵称搜索并严格按 mid 过滤；② 动画/游戏/科技/鬼畜/影视分区 + 多关键词搜 AI 短片/动画/MV。
    空间投稿接口受 WBI 风控(412/-352)，不直接使用；关键词结果预筛：必须有封面、播放量达标、排除教程/测评/行业解读/广告。"""
    import http.cookiejar
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = list(UA.items())
    try:
        opener.open("https://www.bilibili.com/", timeout=20).read()
    except Exception:
        pass

    def search(keyword, tids=None):
        params = {"search_type": "video", "keyword": keyword, "page": 1, "order": "click"}
        if tids:
            params["tids"] = tids
        url = "https://api.bilibili.com/x/web-interface/search/type?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={**UA, "Referer": "https://search.bilibili.com/"})
        with opener.open(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return [v for v in (data.get("data", {}) or {}).get("result", []) if v.get("type") == "video"]

    items, seen, notes = [], set(), []

    # ① 创作者：按昵称搜索 + mid 过滤，只留有封面、播放量 >= 2000 的
    for mid, name in BILI_CREATORS:
        time.sleep(2.0)
        try:
            vids = search(name)
        except Exception as e:
            notes.append(f"{name}: {type(e).__name__} {getattr(e, 'code', '')}")
            continue
        mine = [v for v in vids if v.get("mid") == mid and v.get("pic") and (v.get("play") or 0) >= 2000]
        mine = [v for v in mine if not BILI_BAD.search(strip_html(v.get("title")))]
        mine.sort(key=lambda v: v.get("play", 0), reverse=True)
        for v in mine[:2]:
            if v["bvid"] not in seen:
                seen.add(v["bvid"])
                items.append(_bili_item(v, mid=mid))

    # ② 分区 + 多关键词：只收 AI 生成/AI 驱动的动画、短片、MV、电影片段，必须有封面且播放量 >= 8000
    cand = {}
    zone_kw = [("动画", "1", "AI动画"), ("游戏", "4", "AI游戏"), ("科技", "188", "AI视频"),
               ("鬼畜", "119", "AI MV"), ("影视", "181", "AI电影")]
    calls = [(kw, None) for kw in BILI_VIDEO_KEYWORDS] + [(kw, tid) for _, tid, kw in zone_kw]
    for kw, tid in calls:
        time.sleep(2.0)
        try:
            vids = search(kw, tid)
        except Exception as e:
            notes.append(f"kw {kw}/{tid}: {type(e).__name__} {getattr(e, 'code', '')}")
            continue
        for v in vids:
            t = strip_html(v.get("title"))
            play = v.get("play") or 0
            dur = _bili_duration_sec(v.get("duration"))
            if not v.get("pic") or play < 8000 or dur < 20 or dur > 1800:
                continue
            if BILI_BAD.search(t) or not BILI_AI_VIDEO.search(t + " " + strip_html(v.get("description"))[:120]):
                continue
            cand[v["bvid"]] = v
    ranked = sorted(cand.values(), key=lambda v: -(v.get("play") or 0))
    for v in ranked[:60]:
        if v["bvid"] not in seen:
            seen.add(v["bvid"])
            items.append(_bili_item(v))
    if not items and notes:
        raise RuntimeError("全部 UP 主/关键词拉取失败: " + "; ".join(notes[:3]))
    return items, notes


# ---------------- 其他视频平台（实测不可用，保留适配器占位） ----------------
def fetch_douyin():
    raise RuntimeError("抖音 web 搜索接口需 a_bogus 签名与登录 Cookie，实测超时，暂不可用")


def fetch_ixigua():
    raise RuntimeError("西瓜视频搜索页只返回反爬 JS 壳(未登录拿不到数据)，公开接口不可用")


def fetch_kuaishou():
    raise RuntimeError("快手 GraphQL 返回 result=2 需登录 Cookie 与签名，公开接口不可用")


def fetch_tencent_video():
    raise RuntimeError("腾讯视频搜索页为 JS 壳，公开搜索 API 返回 ret=10401(需签名参数)，暂不可用")


# ---------------- itch.io（占位适配器） ----------------
def fetch_itchio():
    """itch.io 直连在本机被拒绝连接(WinError 10061)，按规则需代理的源不接入，保留位置。"""
    raise RuntimeError("直连失败: WinError 10061 目标计算机积极拒绝，需代理，已排除")


def fetch_qbitai():
    xml = http_get("https://www.qbitai.com/feed", timeout=20)
    root = ET.fromstring(xml)
    items = []
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        items.append({
            "source": "qbitai", "source_id": link, "url": link, "title": strip_html(it.findtext("title")),
            "author": "量子位",
            "timestamps": {"pubdate": norm_ts(it.findtext("pubDate")), "age_basis": "pubdate"},
            "summary": strip_html(it.findtext("description"))[:400], "cover": "",
            "stats": {}, "extra": {"categories": [c.text for c in it.findall("category")]},
        })
    return items[:10], []


# 适配器注册表：enabled=False 表示实测不可用，仅保留接口与原因
ADAPTERS = {
    "github": {"fn": fetch_github, "enabled": True},
    "modelscope": {"fn": fetch_modelscope, "enabled": True},
    "bilibili": {"fn": fetch_bilibili, "enabled": True},
    "douyin": {"fn": fetch_douyin, "enabled": False, "reason": "web 搜索接口需 a_bogus 签名与登录 Cookie，实测超时"},
    "ixigua": {"fn": fetch_ixigua, "enabled": False, "reason": "搜索页只返回反爬 JS 壳，无公开数据接口"},
    "kuaishou": {"fn": fetch_kuaishou, "enabled": False, "reason": "GraphQL 返回 result=2，需登录 Cookie 与签名"},
    "tencent_video": {"fn": fetch_tencent_video, "enabled": False, "reason": "搜索页为 JS 壳，API 返回 ret=10401 需签名"},
    "itchio": {"fn": fetch_itchio, "enabled": False, "reason": "直连被拒绝(WinError 10061)，需代理；按规则排除"},
    "qbitai": {"fn": fetch_qbitai, "enabled": True},
}

# 其他未接入候选：gitee 匿名搜索返回空；jiqizhixin RSS 返回反爬 HTML；huggingface 超时且境外
