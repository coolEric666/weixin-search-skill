# WeixinSearch Skill — 微信公众号学术深度检索

基于 DrissionPage + Edge 的微信公众号学术信息深度检索工具，服务于地质学/古气候研究方向（脂类生物标志物、全新世气候、碳同位素）。

**核心价值**：检索学术数据库覆盖不到、微信独有的信息——
学术会议公告、期刊征稿信息、文献中文解读、课题组动态、顶尖团队科研成果推介。

## 功能特性

| 特性 | 说明 |
|------|------|
| 搜狗优化词搜索 | 双向词典匹配（学术黑话 + 中文科普白话），科普词命中 ×2 加权 |
| 会议/征稿独立展示 | 不再当噪音过滤，独立类别展示 |
| 选择性抓正文 | 仅对 medium 级文章抓正文重判，成本可控 |
| 增量机制 | SHA256(title) 指纹库，第二次起只处理新增 |
| 断点续传 | 每关键词完成即落盘 checkpoint，`--resume` 恢复 |
| 日志分级 | stdout 关键词级摘要 + log 文件逐页明细 |
| HTML 报告 | 标签页导航 + 排序切换 + 契合度标签 |

## 安装

### 依赖

- Python 3.8+
- DrissionPage：`pip install DrissionPage`
- Edge 浏览器（已安装）
- 搜狗微信搜索登录状态（Edge Cookie）

### 克隆

```bash
git clone https://github.com/coolEric666/weixin-search-skill.git
cd weixin-search-skill
```

### 作为 Claude Code Skill 安装

将仓库内容复制到 `~/.claude/skills/weixin-search/`：

```powershell
# Windows (PowerShell)
Copy-Item -Recurse . "$env:USERPROFILE\.claude\skills\weixin-search"
```

## 使用

### 搜索

```bash
cd scripts

# 冒烟测试（3 词 × 2 页，约 1 分钟）
python weixin_comprehensive_search.py --smoke

# 增量检索（推荐）
python weixin_comprehensive_search.py --incremental

# 断点续传（中断后恢复）
python weixin_comprehensive_search.py --incremental --resume

# 可选参数
#   --max-pages N      每关键词最大翻页数（冒烟默认 2，正常默认 100）
#   --log-file PATH    逐页明细日志路径
```

### 生成报告

```bash
python weixin_search_report.py \
  --query "comprehensive_search" \
  --date-start 2025-01-01 --date-end 2026-12-31 \
  --input outputs/comprehensive_results_[最新].json \
  --output outputs/weixin_search_report.html \
  --max-body-fetch 50
```

## 配置文件

`config/weixin_keywords.json` 是唯一需要按研究方向定制的配置：

- `whitelist_accounts`：白名单公众号（分类加分先验，非搜索渠道）
- `directions`：5 个方向（dir1-3 研究方向 + dir4 会议 + dir5 征稿），含 search_queries / academic_jargon / chinese_common_terms
- `exclusion_rules`：中英文领域排除规则
- `info_types`：团队推介 / 课题组动态 / 文献解读

默认配置面向**地质学（脂类标志物/全新世气候/碳同位素）**方向，其他方向用户需自行修改。

## 路径解析规则

脚本路径解析优先级：
1. 仓库相对路径（克隆使用模式）——脚本同级 `../config/`、`outputs/` 目录
2. 本地绝对路径回退（开发者本机模式）——检测到 `d:/CC Agent` 目录时启用

## 已知限制

1. **搜狗微信搜索不支持服务端时间过滤**（tsn/ft/ts/time 参数均实测无效），时间筛选在报告生成时进行
2. 微信"扫一扫继续阅读"验证页文章仅能获取标题/摘要元信息
3. 搜狗微信索引对专业小众公众号覆盖有限
4. 需要 Edge 浏览器登录搜狗微信（Cookie 通常保持数天，过期需扫码）

## 目录结构

```
weixin-search-skill/
├── SKILL.md                    # Claude Code Skill 定义
├── CHANGELOG.md                # 版本变更记录
├── README.md
├── config/
│   └── weixin_keywords.json    # 检索策略 + 分类词典 + 白名单 + 排除规则
└── scripts/
    ├── weixin_comprehensive_search.py   # 搜索 + 增量 + 断点续传
    ├── weixin_search_report.py          # 分类 + 抓正文 + HTML 报告
    └── sogou_weixin.py                  # 底层搜狗接口
```

## License

MIT
