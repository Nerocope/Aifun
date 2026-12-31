# AI 奇趣

收集由 AI 制作的游戏、视频、程序、工具和实验，用大模型筛出相关内容、生成中文介绍与趣味评分，最后输出成一个可直接部署的静态网站。

## 当前进度

- 已打通：来源采集 → LLM 结构化处理 → 静态站点构建
- 可用来源：GitHub、魔搭 ModelScope 创空间、B 站（盯 AI 创作者投稿）、量子位 RSS（均为国内可直接访问）；itch.io 直连被拒，保留适配器占位
- 数据：原始 251 条，发布 162 条（在展 148 条，封存 14 条），全部标记为「待人工确认」
- 站点：纯 HTML + CSS、零 JS，`site/` 共 15 个文件（首页 / works 作品画廊 / tools 工具库 / 10 个分类筛选页 / details 详情与总索引 / assets/style.css），约 1.5 MiB；162 条候选均有真实封面（GitHub 社交预览图 47 张 + B 站补齐 7 张 + 本轮新采 2 张），确实无封面时用纸面书票式渐变兜底
- 自检：编造抽查、凑数、重复、分类、死链、页面均已检查；被下架条目保留在 `data/items.json` 中并标记 `status=rejected` 及原因，不参与构建
- 部署：尚未执行，`site/` 目录可直接用 Trae 一键部署

## 快速开始

纯 Python 标准库实现（Python 3.10+），无第三方依赖，`requirements.txt` 仅作占位：

```bash
pip install -r requirements.txt  # 无第三方依赖，仅确认环境
python pipeline/collect.py       # 采集，输出 data/raw.json
python pipeline/enrich.py        # LLM 处理，输出 data/items.json
python pipeline/build.py         # 构建静态站点，输出 site/（只读本地数据与封面校验缓存，不联网）
python pipeline/build.py --fetch-covers  # 显式联网补齐封面并校验可达性，写回 data/items.json 与 data/cover_cache.json 后再构建
python pipeline/build.py --parent-site ../   # 顶部 Flow 上级站入口地址（默认 ../）；本地纯预览可加 --no-parent-site 关闭
```

本地预览：

```bash
python -m http.server 8000 -d site
```

然后打开 http://localhost:8000/ 。

切换模型：修改 `config/llm.json` 里的 `default`，或运行时指定 `python pipeline/enrich.py zhipu-glm-4.5-flash`，也可以用环境变量 `AIQ_PROVIDER`。

## 环境变量

示例见 `.env.example`（不要提交真实值；`.env` 已加入 `.gitignore`）：

| 变量 | 是否必填 | 说明 |
| --- | --- | --- |
| `GH_TOKEN` | 是 | GitHub 只读令牌，用于仓库搜索（提升配额）。云端可复用 Actions 自带的 `GITHUB_TOKEN` |
| `ZHIPU_API_KEY` | 是（默认模型） | `config/llm.json` 默认项 `zhipu-glm-4-flash` 的 API Key |
| `MODELSCOPE_API_KEY` / `SILICONFLOW_API_KEY` / `DASHSCOPE_API_KEY` | 可选 | 切换 `config/llm.json` 中其他候选模型时按 `api_key_env` 提供 |
| `AIQ_PROVIDER` | 可选 | 覆盖 `config/llm.json` 的 `default` |
| `AIQ_SKIP_SOURCES` | 可选 | 采集时跳过的来源，逗号分隔，如 `bilibili` |

所有密钥只从环境变量读取，`config/llm.json` 只声明 `api_key_env`，不存放明文。

## 云端定时采集

`.github/workflows/collect.yml` 每天定时（也可手动触发）在 Ubuntu 上跑一遍 采集 → LLM 处理 → 构建，并提交更新后的 `data/items.json`、`data/cover_cache.json` 与 `site/`。`data/cover_cache.json` 已随仓库提交，普通构建与 CI 都会读取它补全缺失封面；补封面/刷新校验需本地显式执行 `--fetch-covers`。

- 需要在仓库 Settings → Secrets 里配置 `ZHIPU_API_KEY`；`GH_TOKEN` 使用 Actions 内置的 `GITHUB_TOKEN`。
- 工作流设置 `AIQ_SKIP_SOURCES: bilibili`，跳过依赖 B 站登录态/风控的源，只跑 GitHub、魔搭 ModelScope、量子位等公开源。
- 本地想跳过某些源同样可用：`python pipeline/collect.py --skip bilibili`，或设置环境变量 `AIQ_SKIP_SOURCES=bilibili`，被跳过的源在 `data/health.json` 中记为 `status: "skipped"`。
- 云端仓库不包含 `data/raw.json`（已 gitignore）；`collect.py` 在缺少 `raw.json` 时会先从已提交的 `data/items.json` 恢复历史条目再合并新数据。

## 目录

```
config/llm.json      模型配置（默认用哪家、endpoint、模型名、读取哪个环境变量）
pipeline/sources.py  各来源适配器
pipeline/collect.py  采集
pipeline/enrich.py   单条一次 LLM 调用做结构化
pipeline/build.py    静态站点构建
scripts/bench_models.py  候选模型对比脚本
scripts/audit.py     数据自检脚本
pipeline/calibrate.py 人工校准（rubric 归纳与回归）
.github/workflows/collect.yml  云端定时采集工作流
data/                采集结果、处理后数据、待复核清单、模型对比结果
site/                静态站点产物
```
