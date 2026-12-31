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
- 新增来源：在 `sources.py` 加一个返回 `(items, notes)` 的适配器并注册进 `ADAPTERS`，字段：`source, source_id, url, title, author, timestamps, summary, cover, stats, extra`；`timestamps` 存源侧硬时间戳（epoch 秒，缺失为 `unknown`）+ `age_basis`。

## 内容处理流程
1. `pipeline/collect.py`：跑各适配器，失败不影响其他源，输出 `data/raw.json` + `data/collect_report.json`。
2. `pipeline/enrich.py`：每条内容一次 LLM 调用（配置见 `config/llm.json`），输出相关性、AI 属性与证据、中文标题、简介、主分类、标签（可多个）、趣味评分 1-10；魔搭创空间与 B 站有额外的来源判定规则；已有结果会缓存跳过，输出 `data/items.json`。改分类口径后可跑 `--reclassify`（仅缺失/其他）或 `--reclassify-all`（全量重判）。
3. `pipeline/build.py`：只发布 `relevant=true` 且 `category_group∈{作品,工具}` 的条目，输出 `site/` 与封面报告 `data/cover_report.json`。普通构建只读 `data/cover_cache.json`、不联网、不写 `data/items.json`；`--fetch-covers` 显式联网补取并校验封面后写回数据与缓存。视频类封面不可达时从发布列表排除并记录原因；非视频不可达回退书票；未校验时保留全部条目并在报告标明。

## 分类口径
- 主分类唯一，`category_group` 分两组：
  - 作品组（AI 生成/制作的成品）：游戏、视频、图像艺术、音乐、实验
  - 工具组（给人用 AI 的软件/应用）：开发工具、内容创作工具、生产力工具
  - 其他：无法归类。
- `tags` 允许一条内容多个标签（0~5 个），不影响唯一主分类。

## 页面清单（纯 HTML + CSS，零 JS 依赖，共 15 个文件）
- `site/index.html`：首页（编辑导语 + 封面头条 + 作品/工具精选 + 时效规则 + 封面说明）。
- `site/works.html` / `site/tools.html`：作品画廊 / 工具索引；分类筛选为静态多页链接（`works-<slug>.html` / `tools-<slug>.html`，当前 10 个分类页）。
- `site/details.html`：全部条目详情与总索引（162 条），用 CSS `:target` 显示 `#d-<hash>` 对应条目；未命中锚点时显示总索引，命中时用相邻兄弟选择器隐藏索引（不依赖 `:has`）。
- `site/assets/style.css`：公共样式（纸上档案风，CSS 变量；工具盒装 / 程序深色终端语义；无封面书票按分类变体）。
- 顶部导航含可配置的上级站入口「↖ Flow 上级站」（`--parent-site`，默认 `../`，`--no-parent-site` 可关闭），挂载在 Flow `/ai-fun/` 下可一键返回主站。
- 约束：卡片与导航全部是真实 `<a href>`，无 `<script>`、无内联 `on*` 属性；卡片外层「直达原页」新标签打开（`rel="noopener noreferrer"`），无有效链接时不渲染；本地双击 `index.html`（file://）与部署后行为一致；产物不含内部审阅页；页面不展示规则/缓存/构建/评分算法等生产过程说明。

## 部署方式
- Trae 一键部署，仅接受静态产物：`site/` 必须有非空 `index.html`，文件数 ≤ 99，总体积 ≤ 50 MiB；只能在会话内手动发起。
- 当前产物 15 个文件、约 1.5 MiB，满足限制。
- 采集/构建与部署解耦：先跑完脚本，再在会话里发起部署。

## 里程碑
- M1（已完成）：打通采集 → LLM 处理 → 静态站点，产出 30-50 条真实数据。
- M2：接入更多可用国内源（补充 B 站作品类关键词/其他社区），扩充到稳定 100+ 条。
- M3：人工确认流程落地（评分复核后发布）、定期更新、实际部署上线。
