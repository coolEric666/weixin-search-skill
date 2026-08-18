---
name: weixin-search
description: "微信公众号学术深度检索。搜狗优化词搜索 + 白名单分类加分先验，双向词典分类（学术黑话 + 中文科普白话），会议/征稿独立展示，选择性抓正文，增量机制降本。生成带标签页导航和排序的 HTML 报告。触发词：微信公众号搜索、查微信文章、weixin search、检索公众号、深度检索、微信增量检索"
metadata:
  version: "3.2.0"
  last_updated: "2026-08-18"
  status: active
  task_type: open-ended
---

# WeixinSearch v3.2 — 微信公众号学术深度检索

基于 DrissionPage + Edge 的微信文章检索工具。**目标：检索微信公众号渠道发布的研究领域前沿信息全景**——学术论文、顶尖团队科研成果推介、学术会议公告、期刊征稿信息、文献中文解读、课题组动态。服务于论文写作与科研学习规划。

> **v3.2 更新**（2026-08-18）：检索策略优化（覆盖率 +48%）、白名单扩容（7→19 个）、科普词典迭代（71→81 词）、断点续传、日志分级、数据口径理清。详见 [CHANGELOG](CHANGELOG.md)。

> v3.0 重构说明：纠正 v2.1"学术黑话守门、会议征稿当噪音"的目标函数错误。现采用双向词典（学术黑话 + 中文科普白话）匹配中文科普文，会议/征稿作为独立目标类别，新增混合渠道与增量机制。

## 核心特性

| 特性 | 说明 |
|------|------|
| **混合渠道** | 搜狗优化词广撒网 + 白名单高质量地学公众号定向补 dir1/dir2 |
| **双向词典** | 学术黑话(academic_jargon) + 中文科普白话(chinese_common_terms)，科普词命中×2 加权 |
| **会议/征稿独立** | 不再当噪音过滤，独立类别展示，靠搜索端学科限定词降跨学科噪音 |
| **选择性抓正文** | 仅对 level=medium（疑似相关）的文章抓正文重判，high/low 不抓，成本可控 |
| **增量机制** | seen_hashes.json 指纹库，第二次起只处理新增文章 |
| **健壮翻页** | 反爬检测 + 自动重试 + 随机延时 + 连续空页停止 |
| **交互式报告** | 标签页切换方向 + 排序切换（时间/契合度）+ 新增/累计视图 |

## 依赖

- Python 3.8+
- DrissionPage (`pip install DrissionPage`)（主搜索，登录态深覆盖）
- jieba（词典挖掘用，运行时无需）
- Edge 浏览器（已安装）
- 搜狗微信搜索登录状态（Edge Cookie）

## 工具文件

| 文件 | 功能 |
|------|------|
| `d:/CC Agent/tools/weixin_comprehensive_search.py` | 全量搜索 + 白名单定向 + 增量比对 |
| `d:/CC Agent/tools/weixin_search_report.py` | 双向词典分类 + 选择性抓正文 + HTML 报告 |
| `d:/CC Agent/tools/sogou_weixin.py` | 底层工具（urllib）：search 搜文章、article 抓正文 |
| `d:/CC Agent/paleosearch/data/weixin_keywords.json` | **微信专用关键词配置**（双向词典 + 白名单 + 排除规则） |
| `d:/CC Agent/outputs/weixin-search/seen_hashes.json` | 增量指纹库（自动生成维护） |

## 关键词配置（weixin_keywords.json）

**不再在 SKILL.md 内联关键词**，统一由 `weixin_keywords.json` 管理。结构：

- `whitelist_accounts`：白名单公众号（恒星日记/地球科学进展/天然有机质研究情报/Molecular Geobiology/石油地质青年/Marine Sedimentology/中科院地环所起步，用户可补）
- `directions`：5 个方向，每个含 `search_queries`（搜狗搜索词，英文+中文用 `-` 连接防拆分）、`academic_jargon`（学术黑话，兜底）、`chinese_common_terms`（中文科普白话，从真实数据挖掘，命中×2 加权）
- `info_types`：3 类补充信息——team_research（团队推介）、lab_news（课题组动态）、literature_review（文献解读）
- `exclusion_rules`：中英文领域排除规则（医学/工程/分子生物学/非学术噪音），替代 v2.1 失效的纯英文规则

**三大研究方向**：①脂类生物标志物 ②全新世气候 ③碳同位素。会议/征稿为独立目标类别（dir4/dir5）。

## 交互式工作流

### Step 1: 检索模式选择

```
请选择检索模式：
  [1] 增量检索（只处理上次以来的新增文章，推荐）
  [2] 全新检索（全量抓取）
  [3] 冒烟测试（小规模验证，~1 分钟）

耗时说明：
- 冒烟测试：~1 分钟（3 词 × 2 页，已验证）
- 增量检索：5-15 分钟（取决于关键词数量，增量机制避免重复抓取）
- 全新检索（全量）：45-90 分钟

**注意**：搜狗微信搜索不支持服务端时间过滤，时间范围筛选在报告生成阶段（客户端）进行。
```

### Step 2: 时间范围选择

```
  [1] 最近 1 个月  [2] 最近 3 个月  [3] 最近 6 个月
  [4] 最近 1 年   [5] 最近 2 年   [6] 自定义
```

### Step 3: 混合渠道搜索（v3.2）

```bash
# 增量检索（推荐）
python "d:/CC Agent/tools/weixin_comprehensive_search.py" --incremental

# 断点续传（中断后恢复）
python "d:/CC Agent/tools/weixin_comprehensive_search.py" --incremental --resume

# 冒烟测试
python "d:/CC Agent/tools/weixin_comprehensive_search.py" --smoke

# 可选参数
#   --max-pages N      每关键词最大翻页数（冒烟默认 2，正常默认 100）
#   --log-file PATH    逐页明细日志路径
#   --resume           从上次中断处继续
```

脚本自动：
1. 启动 Edge + 登录检测（Cookie 保持，多数免扫码）
2. 加载 weixin_keywords.json 的 search_queries（搜狗优化词，URL 编码）
3. 搜狗优化词：每词翻页（反爬检测+重试+连续3空/重复页停止）
4. 去重（标题+链接）+ 增量比对 seen_hashes（SHA256(title)，已见跳过）
5. 每关键词完成即保存 checkpoint（支持 --resume 断点续传）
6. 逐页明细写入 log 文件，stdout 仅输出关键词级摘要
7. 输出 comprehensive_results_[mode]_[timestamp].json（带标识，不覆盖基线）

### Step 4: 双向词典分类 + 选择性抓正文（v3.2）

```bash
python "d:/CC Agent/tools/weixin_search_report.py" \
  --query "comprehensive_search" \
  --date-start [起始] --date-end [结束] \
  --input "d:/CC Agent/outputs/weixin-search/comprehensive_results_[最新].json" \
  --output "d:/CC Agent/outputs/weixin-search/weixin_search_[时间戳].html" \
  --max-body-fetch 50
```

v3.2 改进：
- B3 修复：泛化词（温度/沉积/微生物等）单独命中不计分，需 ≥2 科普词共现
- B4 修复：日期排序用 parse_date 转换为 ISO 格式，支持混合时间格式
- P0-4：抓正文仅限 dir1/2/3 的 medium（会议/征稿不再触发），受 --max-body-fetch 上限约束
- B2 修复：抓正文重判为 low 的文章正确过滤

分类逻辑：
1. **时间过滤**：丢弃时间范围外（parse_date 支持标准格式 + 相对时间"N小时前/昨天"）
2. **中文排除规则**：命中医学/工程/分子生物/非学术噪音词且无地学例外词 → 移除
3. **双向词典评分**：
   - chinese_common_terms 命中 → 权重 ×2（科普优先），阈值降至 1
   - academic_jargon 命中 → 权重 ×1
   - 标题命中再 ×2
4. **会议/征稿独立**：dir4/dir5 不再因不含学术黑话被过滤；命中本类词 +（地学领域词 OR 白名单号）即保留并独立展示
5. **方向模糊降级**：仅在 dir1/2/3 之间判（前两名分差≤2 降级），dir4/5 不参与
6. **契合度等级**：⭐⭐⭐ high(≥10) / ⭐⭐ medium(≥5) / ❌ low(<5 过滤)
7. **选择性抓正文**：对 level=medium 的文章，调 `sogou_weixin.py article` 抓正文，正文重跑双向词典计分 → 升级 high 或降级 low；失败（微信验证页/超时）保留 medium

### Step 5: 更新增量指纹库

本次新增文章的 SHA256(title) 写入 seen_hashes.json，更新 last_run/stats。注：指纹不含 link（搜狗 link 含唯一 token，会导致增量失效）。

### Step 6: 输出报告

```
✅ 深度检索完成！
📊 模式: 增量/全新 | 📅 时间范围: [起]~[止]
📈 检索统计:
   - 搜索词: [N] 个 + 白名单号 [M] 个
   - 原始结果: [Y] 条 | 去重后: [Z] 条
   - 增量跳过(已读): [K] 条 | 本次新增: [A] 条
   - ⭐⭐⭐ 高契合 [B] | ⭐⭐ 中契合 [C]（其中抓正文重判 [D] 篇）
   - ❌ 过滤 [E] 条（低契合 + 排除）
   - 🎤 会议 [F] | 📝 征稿 [G] | 🏆 团队推介 [H] | 📚 文献解读 [I]
📄 报告: weixin_search_[时间戳].html
```

## 契合度评分算法

```python
# 双向词典匹配
for term in chinese_common_terms:   # 科普白话 ×2
    if term in text: score += colloquial_weight * 2
for term in academic_jargon:          # 学术黑话 ×1
    if term in text: score += academic_weight

# 标题命中再 ×2
if term in title: score *= 2

# 会议/征稿独立类别（不再 return other/low）
if is_conference_or_cfp and (hit_geo_term or from_whitelist):
    keep as dir4/dir5 independently

# 模糊降级仅 dir1/2/3 间
if top2_diff(dir1/2/3) <= 2: downgrade()

# 等级
high: score>=10 | medium: score>=5 | low: <5 (过滤)
```

## HTML 报告

- **标签页导航**：全部 / dir1-3 / 会议 / 征稿 / 团队推介 / 文献解读 / 其他
- **排序**：按契合度（默认）/ 按时间
- **视图**：本次新增 / 历史累计（增量模式）
- 卡片显示：标题、公众号、时间、契合度标签、命中关键词、正文预览（若已抓）
- 纯 JS，兼容微信内置浏览器

## 触发词

```
「搜索微信公众号」「查微信文章」「微信公众号检索」
「深度检索公众号」「微信增量检索」「weixin search」
「检索会议征稿」「查公众号前沿信息」
```

## 预计耗时（v3.2，含断点续传 + 日志分级）

| 模式 | 耗时 | 说明 |
|------|------|------|
| 冒烟测试 | ~1 分钟 | 3 词 × 2 页，已验证 35 秒 |
| 增量检索 | 5-15 分钟 | 增量机制避免重复抓取 |
| 全新检索（全量） | 45-90 分钟 | 不推荐，优先用增量 |
| 选择性抓正文（medium 约 100 篇） | +3-8 分钟 | 限 dir1/2/3，上限 50 篇 |

**已知限制**：搜狗微信搜索不支持服务端时间过滤，无法在抓取阶段按时间筛选。时间范围过滤在报告生成时进行（客户端过滤）。

## 注意事项

1. **搜狗反爬**：已加随机延时 + 反爬检测 + 重试；建议每日全量不超过 1-2 次，其余用增量
2. **登录状态**：Edge Cookie 通常保持数天，过期需扫码一次
3. **白名单**：已降级为分类加分先验（不再作为搜索渠道），已从基线数据挖掘扩容至 19 个（v3.2）
4. **正文抓取失败**：微信"扫一扫继续阅读"验证页文章仅得标题/摘要，保留 medium 不阻塞
5. **断点续传**：`--resume` 从中断处继续，每关键词完成即保存 checkpoint
6. **日志分级**：逐页明细写入 log 文件（默认 `outputs/weixin-search/search_*.log`），stdout 仅关键词级摘要
5. **科普词典迭代**：chinese_common_terms 从真实数据挖掘，跑一次看 dir1/dir2 是否回升，再补词
6. **数据口径**：
   - **规范基线**：`comprehensive_results_dedup.json`（14,402 条，已去重）
   - **原始数据**：`comprehensive_results_raw.json`（18,437 条，含 4,035 条重复，仅供存档）
   - 新生成文件：`comprehensive_results_[mode]_[timestamp].json`（带标识，不覆盖基线）

## 已知限制

1. 搜狗微信索引对专业小众号覆盖有限，白名单定向补此缺口
2. 微信服务端验证页导致部分正文不可抓取
3. mp.weixin.qq.com 链接建议复制到微信内置浏览器打开
