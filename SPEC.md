# SPEC

## 定位与收录标准
- AI 奇趣：收录「由 AI 制作/生成/编写」的游戏、视频、程序、工具、实验等有趣作品，中文介绍，面向国内读者。
- 收录：作品本身由 AI 生成或直接编写，且原文（标题/简介）有明确说明。
- 排除：教程/课程/合集/引流广告、新闻评测、供人使用的 AI 工具平台或框架（不是 AI 做的作品）、原文没提 AI 的内容。
- 不编造：原文没有的细节一律写「未知」；`ai_evidence` 只能来自原文。
- 评分不自动发布：新条目统一 `status = "pending_review"`，页面展示「待人工确认」。

## 数据源与优先级
- 只用国内可直接访问的源；需代理的（YouTube/Reddit/X/Product Hunt/HuggingFace/itch.io）不做。
- 当前可用：
  - GitHub：AI 直接编写的作品/程序/实验，每次配额约 20 条（约原先 1/3）；判定走「作品由 AI 制作」严格标准。
  - 魔搭 ModelScope 创空间：可直接在线体验的 AI 应用/Demo，经 sitemap 发现、逐个详情 API 取描述与封面，每次约 30 条；判定标准为「明确的 AI 能力应用」。
  - B 站：盯一批 AI 创作者（`BILI_CREATORS`），按 UP 主投稿拉取；空间接口被 412/-352 风控拦截，降级为按昵称搜索并严格按 mid 过滤。
  - 量子位 RSS：多为新闻，命中率低，保留作补充。
- 不可用（保留适配器与原因）：itch.io（直连被拒 WinError 10061，需代理，已禁用）；ModelScope 旧列表接口 404 但 sitemap + 详情 API 可用；Gitee 匿名搜索返回空；机器之心 RSS 反爬 HTML。
- 每个源独立采集，单源失败不影响其他源；每次运行写入 `data/health.json`（status/count/elapsed/last_success_at/reason）。
- 新增来源：在 `sources.py` 加一个返回 `(items, notes)` 的适配器并注册进 `ADAPTERS`，字段：`source, source_id, url, title, author, published_at, summary, cover, stats, extra`。

## 内容处理流程
1. `pipeline/collect.py`：跑各适配器，失败不影响其他源，输出 `data/raw.json` + `data/collect_report.json`。
2. `pipeline/enrich.py`：每条内容一次 LLM 调用（配置见 `config/llm.json`），输出相关性、AI 属性与证据、中文标题、简介、主分类、标签（可多个）、趣味评分 1-10；魔搭创空间与 B 站有额外的来源判定规则；已有结果会缓存跳过，输出 `data/items.json`。改分类口径后可跑 `--reclassify`（仅缺失/其他）或 `--reclassify-all`（全量重判）。
3. `pipeline/build.py`：只发布 `relevant=true` 的条目，输出 `site/` 和待复核清单 `data/review_queue.json`。

## 分类口径
- 主分类唯一，`category_group` 分两组：
  - 作品组（AI 生成/制作的成品）：游戏、视频、图像艺术、音乐、实验
  - 工具组（给人用 AI 的软件/应用）：开发工具、内容创作工具、生产力工具
  - 其他：无法归类。
- `tags` 允许一条内容多个标签（0~5 个），不影响唯一主分类。

## 页面清单（纯 HTML + CSS，零 JS 依赖，共 5 个文件）
- `site/index.html`：首页，只放能玩能看能直接体验的作品（游戏/视频/图像艺术/音乐/实验），按趣味分排序；分类筛选用纯 CSS radio 实现。
- `site/tools.html`：工具库二级入口（内容创作/开发/生产力），同样纯 CSS 筛选；首页只通过顶部导航链接进入。
- `site/details.html`：全部详情区（作品+工具），用 CSS `:target` 显示 `#i-<id>` 对应条目，刷新/直链不 404；返回链接按作品/工具回到对应列表。
- `site/style.css`：公共样式（深色、桌面多列、手机单列），含封面缺失时的类目色块 + 类型图标兜底样式。
- `site/items.json`：发布数据（供数据复用，页面本身不依赖 JS 读取）。
- 约束：卡片与导航全部是真实 `<a href>`；本地双击 `index.html`（file://）与部署后行为一致。

## 部署方式
- Trae 一键部署，仅接受静态产物：`site/` 必须有非空 `index.html`，文件数 ≤ 99，总体积 ≤ 50 MiB；只能在会话内手动发起。
- 当前产物 54 个文件、约 102 KiB，满足限制。
- 采集/构建与部署解耦：先跑完脚本，再在会话里发起部署。

## 里程碑
- M1（已完成）：打通采集 → LLM 处理 → 静态站点，产出 30-50 条真实数据。
- M2：接入更多可用国内源（补充 B 站作品类关键词/其他社区），扩充到稳定 100+ 条。
- M3：人工确认流程落地（评分复核后发布）、定期更新、实际部署上线。
