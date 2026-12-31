# AGENTS

## 代码入口
- `pipeline/sources.py`：来源适配器。新增/调整来源改这里，注册表在文件底部 `ADAPTERS`。
- `pipeline/collect.py`：采集入口，按 `ADAPTERS` 逐源运行（单源失败不影响其他源），与历史数据合并后输出 `data/raw.json`，并写 `data/health.json` 记录各源状态。
- `pipeline/enrich.py`：LLM 处理入口，输出 `data/items.json`（`status` 固定 `pending_review`）。
- `pipeline/build.py`：唯一静态站点构建入口（纸上策展档案模板），输出 `site/` 与 `data/cover_report.json`。普通构建只读 `data/items.json` 与 `data/cover_cache.json`，不联网、不写回 `data/items.json`；显式 `--fetch-covers` 才联网补取封面（GitHub 社交预览图 / B 站 view 接口 / 魔搭创空间封面）、校验可达性并写回 `data/items.json` 与 `data/cover_cache.json`。
- `config/llm.json`：模型配置，`default` 指定默认配置项；每项含 `endpoint`、`model`、`api_key_env`、`json_mode`。
- `scripts/bench_models.py`：候选模型对比脚本，结果写入 `data/model_bench.json`。
- `scripts/audit.py`：自检脚本（shorts 凑数 / dups 重复 / cats 分类抽查 / links 死链 / sample 抽样核对原文），结果写入 `data/audit_report.json`；被下架条目在 `data/items.json` 中标记 `status: "rejected"` 和 `drop_reason`，`build.py` 会自动排除。

## 常用命令
环境变量：`GH_TOKEN`、`ZHIPU_API_KEY`（其他模型需按 `config/llm.json` 里的 `api_key_env` 提供）。

```bash
python pipeline/collect.py     # 采集
python pipeline/enrich.py      # LLM 处理（默认配置；可传配置名或用 AIQ_PROVIDER 覆盖）
python pipeline/enrich.py --reclassify      # 按新分类口径补判缺失/其他条目
python pipeline/enrich.py --reclassify-all  # 全量重判主分类与标签
python pipeline/build.py       # 构建站点（输出 site/：首页/作品/工具/10 个分类页/详情与总索引/样式，共 15 个文件）
python pipeline/build.py --fetch-covers  # 显式联网补齐并校验封面，写回 data/items.json、data/cover_cache.json 后再构建
python pipeline/build.py --parent-site ../  # 顶部 Flow 上级站入口地址（默认 ../）；--no-parent-site 或 --parent-site "" 可关闭（本地预览用）
python scripts/bench_models.py # 模型对比
```

只改页面样式/结构时，直接 `python pipeline/build.py` 重建 `site/` 即可，不需要重新采集和调 LLM。

## 本地预览
```bash
python -m http.server 8000 -d site
```
访问 http://localhost:8000/ 。

## 约束
- 纯 Python 标准库，不引入第三方依赖。
- 不伪造数据、不模拟接口返回；源不可用时在 `collect_report.json` 记录原因，不阻塞其他源。
- 部署走 Trae 一键部署，只在会话内手动发起；`site/` 需保持非空 `index.html`、文件数 ≤ 99、体积 ≤ 50 MiB。
- 新增页面/文件会改变文件数，注意不要超过 99 个。
