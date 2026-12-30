# 人工校准闭环说明（rubric 版）

目标：用用户审核时“留 / 删”的结果，反推出**内容与体验维度上的评分标准（rubric）**，替代之前手写硬规则的做法。核心不是写 if-else 条件，而是让模型读原文、归纳人为什么留下它，再把这些特征变成可执行的带权重评分维度。

## 1. 审阅页
- 文件：`review/review.html`（单文件，内联 CSS/JS，无外部依赖、无后端）；构建时复制到 `site/review.html`。
- 打开方式：手机/电脑浏览器直接打开本地文件，或部署后访问站点下的 `review.html`。
- 每屏一条，只显示封面、标题、来源、简介、AI 证据；底部“留 / 删”两个大按钮，支持“上一条”“撤销上一步”；进度存 localStorage；右上角可随时导出。
- 导出 `labels.json` 格式：

```json
[
  {"id": "modelscope:YEYIstart/shouye-nightwatch-upload", "decision": "keep", "time": "2026-12-31T02:45:00.000Z"},
  {"id": "github:specmatic/specmatic", "decision": "delete", "time": "2026-12-31T02:46:10.000Z"}
]
```

把导出的文件保存为 `data/labels.json` 即可。

## 2. 选样记录（内部）
- `data/review_sample.json`：20 条样本的 id、内部桶别（明显该留 / 边缘可疑 / 明显该删 / 随机）、标题、分类、分数。
- 20 条分布：明显该留 6、边缘可疑 6、明显该删 4、随机 4（固定种子 `20261231`）。桶别只在内部文件里，审阅页不显示。

## 3. rubric 结构（`config/review_rules.json`）
- `dimensions[]`：6~8 个共同特征维度，每个维度包含：
  - `id` / `name`：维度标识与中文短名
  - `description`：可判定的描述，要求往内容和体验上靠，禁止“有没有封面 / 标题长短 / 字数”这类表面特征
  - `anchors["0"]`、`anchors["full"]`：零分与满分锚点描述（`score_range` 默认 0~5，可加 `anchors["mid"]` 可选）
  - `weight`：权重，所有维度之和为 1.0
  - `evidence_sample_ids`：依据的标注样本 id
- `scoring`：`formula = 10 * Σ(weight_i * score_i / 5)`，`threshold` 为留/删判定阈值。
- `calibration`：保留/删除样本 id、特征归纳说明、删样本反例说明。
- `regression`：回归验证时间、样本数、一致率和逐条不一致记录。

当前文件是空模板，`dimensions` 为空，等 `labels.json` 回来后由脚本填充。

## 4. 脚本入口：`pipeline/calibrate.py`
依赖：`config/llm.json` 里配置的模型环境变量（当前默认智谱 `GLM_API_KEY`）；GitHub 读取可选设置 `GITHUB_TOKEN` 或 `GH_TOKEN`。

```bash
# 第 1~2 步：逐条打开原始页面（GitHub 仓库+README / B 站 view 接口 / 魔搭创空间接口），
# 用 LLM 写“为什么值得上站”或“为什么该删”的具体观察，输出 data/review_observed.json
python pipeline/calibrate.py observe

# 第 3~5 步：把 20 条理由（含删样本反例）一起归纳成 6~8 个维度，写入 config/review_rules.json
python pipeline/calibrate.py induce

# 第 6 步：用 rubric 给 20 条打分，对照 labels.json 报告一致率与逐条差异，输出 data/review_regression.json
python pipeline/calibrate.py regress

# 一次跑完三步
python pipeline/calibrate.py all
```

可选参数：`--labels PATH`（默认 `data/labels.json`）、`--sample PATH`、`--items PATH`、`--provider NAME`（覆盖 `config/llm.json` 默认模型）、`--workers N`。

### 各步做什么
1. **observe（读原文 + 写理由）**
   - 对每条已标注样本按来源抓原始信息：GitHub 调 repo API + README 原文片段；B 站调 `x/web-interface/view` 拿真实标题/简介/分区/时长/播放；魔搭调创空间详情 API 拿真实描述/标签/访问量。抓取失败会记录 `fetch_failed`，不允许用中文简介冒充原文写理由。
   - 每条调一次 LLM，输出 `what_it_is`、`why_keep`（或 `why_delete`）、`evidence`，理由必须是基于原文的具体观察，禁止“很有创意”“很有趣”这类套话。
   - 结果落到 `data/review_observed.json`，人工可复核/手改。
2. **induce（归纳 rubric）**
   - 把保留样本的理由和删除样本的反例一起喂给 LLM，要求收敛出 6~8 个内容/体验维度，每维给出可判定描述、零分/满分锚点、权重（和为 1）、建议阈值，并阻断表面特征。
   - 输出先做本地校验（维度数 6~8、权重和≈1、锚点非空、无表面特征词），通过后写入 `config/review_rules.json`（`status=ready`）。
3. **regress（回归验证）**
   - 按 rubric 给 20 条逐维打分（LLM 只打各维 0~5，总分由脚本按公式计算），与标注对比输出一致率。
   - 不一致的条目逐条给出“特征定义问题 / 标注问题”的初判与依据，写入 `data/review_regression.json`，人工最终裁定。
4. **替换硬编码打分**：`regress` 一致率确认后，再把 `pipeline/` 里的规则打分替换成读取 rubric 的加权评分（在 rubric 定稿后进行，本轮不启用）。

## 5. 与旧流程的差别
- 旧：人工从标注里手写 `if 条件 → 拒收/降分` 硬规则，字段是 `condition` / `action`。
- 新：模型读原文归纳人的偏好 → 形成多维加权 rubric → 只做打分与阈值判定；不再维护条件规则列表，也不依赖封面/标题长度这类表面特征。
