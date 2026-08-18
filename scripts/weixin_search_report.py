#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微信公众号检索 HTML 报告生成器（v3.2 版）。

核心改造：
- 双向词典分类（学术黑话 academic_jargon + 中文科普白话 chinese_common_terms，科普×2 加权）
- 会议/征稿独立类别（不再因不含学术黑话被过滤）
- 中文领域排除规则（替代失效的纯英文规则）
- 模糊降级仅 dir1/2/3 间（修复跨体系比分 bug）
- parse_date 支持相对时间（N小时前/昨天/刚刚）
- 选择性抓正文（level=medium 调 sogou_weixin.py article 重判）
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from html import escape


# 研究方向 + 独立类别配置
DIRECTIONS = {
    "dir1_biomarker": {"name": "脂类生物标志物开发与应用", "short_name": "脂类生物标志物", "icon": "🧪", "color": "#2E7D32", "bg_color": "#E8F5E9"},
    "dir2_holocene": {"name": "全新世气候变化与人类适应", "short_name": "全新世气候与人类适应", "icon": "🌍", "color": "#1565C0", "bg_color": "#E3F2FD"},
    "dir3_carbon": {"name": "碳同位素与生态系统碳循环", "short_name": "碳同位素与碳循环", "icon": "⚛️", "color": "#6A1B9A", "bg_color": "#F3E5F5"},
    "dir4_conference": {"name": "学术会议", "short_name": "学术会议", "icon": "🎤", "color": "#E65100", "bg_color": "#FFF3E0"},
    "dir5_cfp": {"name": "征稿信息", "short_name": "征稿信息", "icon": "📝", "color": "#C62828", "bg_color": "#FFEBEE"},
    "team_research": {"name": "顶尖团队科研推介", "short_name": "团队推介", "icon": "🏆", "color": "#6A1B9A", "bg_color": "#F3E5F5"},
    "lab_news": {"name": "课题组动态", "short_name": "课题组动态", "icon": "🔬", "color": "#00838F", "bg_color": "#E0F7FA"},
    "literature_review": {"name": "文献解读", "short_name": "文献解读", "icon": "📚", "color": "#283593", "bg_color": "#E8EAF6"},
    "academic": {"name": "其他学术信息", "short_name": "其他学术", "icon": "📢", "color": "#546E7A", "bg_color": "#ECEFF1"},
}


# 路径解析（可移植）：仓库相对路径优先，本地 d:/CC Agent 兜底
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def load_keywords_config():
    """加载微信专用关键词配置（weixin_keywords.json，与 PaleoSearch 分离）。"""
    candidates = [
        os.path.join(_SCRIPT_DIR, "..", "config", "weixin_keywords.json"),
        "d:/CC Agent/paleosearch/data/weixin_keywords.json",
    ]
    config_path = next((p for p in candidates if os.path.exists(p)), candidates[-1])
    if not os.path.exists(config_path):
        print(f"[WARN] 关键词配置不存在: {config_path}，回退到空配置")
        return {}
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


# 地学领域判定词（用于会议/征稿保留条件 + 排除例外）
GEO_TERMS = ["地质", "地学", "古气候", "古环境", "古温度", "地球化学", "第四纪", "全新世",
             "更新世", "碳同位素", "石笋", "季风", "沉积", "brgdgt", "gdgt", "正构烷烃",
             "叶蜡", "化石", "岩芯", "湖泊沉积", "泥炭", "黄土", "碳循环", "冻土"]

# B3 修复：泛化词集合（单独命中不足以判定方向，需 ≥2 科普词共现或 1 科普 + 1 学术黑话）
GENERIC_TERMS = {"温度", "沉积", "微生物", "土壤", "有机", "适应", "文明", "细菌",
                "变化", "千年", "之后", "排放", "农业", "湿地", "模型", "记录",
                "环境", "气候", "生态", "全球", "分析", "研究", "发现", "揭示"}


def calculate_relevance(title, summary, keywords_config, account=None, full_text=None):
    """双向词典分类（v3.2）。

    - chinese_common_terms 命中 ×2 加权（科普优先），阈值降至 1
    - academic_jargon 命中 ×1
    - 标题命中再 ×2
    - B3 修复：泛化词单独命中不计分，需 ≥2 科普词共现或混合命中
    - 会议/征稿独立类别，保留条件=命中本类词 +（地学词 OR 白名单号）
    - 模糊降级仅 dir1/2/3 之间
    - 中文+英文排除规则
    返回: (direction_id, relevance_level, matched_keywords)
    """
    title_lower = (title or "").lower()
    summary_lower = (summary or "").lower()
    ft_lower = (full_text or "").lower()
    # 标题、摘要、正文（若有）合并文本用于匹配
    text = (title_lower + " " + summary_lower + " " + ft_lower).strip()

    directions = keywords_config.get("directions", {})
    info_types = keywords_config.get("info_types", {})
    scoring = keywords_config.get("_scoring", {})
    academic_weight = scoring.get("academic_weight", 1)
    colloquial_weight = scoring.get("colloquial_weight", 2)
    min_threshold = scoring.get("min_score_threshold", 3)
    colloquial_threshold = scoring.get("colloquial_threshold", 1)
    high_t = scoring.get("high_threshold", 10)
    med_t = scoring.get("medium_threshold", 5)

    scores = {}
    matched = {}
    colloquial_hit_dirs = set()

    # === 双向词典匹配（dir1/2/3） ===
    for dir_id in ("dir1_biomarker", "dir2_holocene", "dir3_carbon"):
        dir_data = directions.get(dir_id, {})
        academic_terms = dir_data.get("academic_jargon", [])
        colloquial_terms = dir_data.get("chinese_common_terms", [])

        a_hits, c_hits = [], []
        for term in academic_terms:
            t = term.lower()
            if not t:
                continue
            if t in title_lower:
                a_hits.append(term); a_hits.append(term)  # 标题 ×2
            elif t in summary_lower or t in ft_lower:
                a_hits.append(term)
        for term in colloquial_terms:
            t = term.lower()
            if not t:
                continue
            if t in title_lower:
                c_hits.append(term); c_hits.append(term)
                colloquial_hit_dirs.add(dir_id)
            elif t in summary_lower or t in ft_lower:
                c_hits.append(term)
                colloquial_hit_dirs.add(dir_id)

        total = len(a_hits) * academic_weight + len(c_hits) * colloquial_weight

        # B3 修复：泛化词共现约束
        # 如果只有 1 个科普词命中且是泛化词，且无学术黑话命中 → 不算有效匹配
        unique_c = list(set(c_hits))
        unique_a = list(set(a_hits))
        if len(unique_c) == 1 and unique_c[0] in GENERIC_TERMS and len(unique_a) == 0:
            total = 0  # 单个泛化词不足以判定方向

        scores[dir_id] = total
        matched[dir_id] = {"academic": unique_a, "colloquial": unique_c, "total": total}

    # === 会议/征稿独立类别 ===
    conf_keywords = directions.get("dir4_conference", {}).get("keywords", [])
    cfp_keywords = directions.get("dir5_cfp", {}).get("keywords", [])
    is_conf = any(k.lower() in text for k in conf_keywords if k)
    is_cfp = any(k.lower() in text for k in cfp_keywords if k)

    whitelist_names = {w.get("name", "") for w in keywords_config.get("whitelist_accounts", [])}
    is_whitelist = account in whitelist_names if account else False
    has_geo = any(g.lower() in text for g in GEO_TERMS)

    # === 排除规则（中文+英文，带例外词） ===
    for rule_id, rule in keywords_config.get("exclusion_rules", {}).items():
        rule_zh = [k.lower() for k in rule.get("zh", []) if k]
        rule_en = [k.lower() for k in rule.get("en", []) if k]
        all_kw = rule_zh + rule_en
        if any(k in text for k in all_kw):
            exceptions = [e.lower() for e in rule.get("exception_keywords", []) if e]
            if not any(e in text for e in exceptions):
                return None, "excluded", []

    # === 确定主方向 ===
    research_scores = {d: scores.get(d, 0) for d in ("dir1_biomarker", "dir2_holocene", "dir3_carbon")}
    best_research = max(research_scores, key=research_scores.get)
    best_research_score = research_scores[best_research]

    # 有科普词命中的方向，阈值降低
    effective_threshold = colloquial_threshold if best_research in colloquial_hit_dirs else min_threshold

    tag = None
    if is_conf and (has_geo or is_whitelist):
        tag = "🎤 会议"
    if is_cfp and (has_geo or is_whitelist):
        tag = "📝 征稿"

    all_matched = []
    if best_research_score >= effective_threshold:
        dir_id = best_research
        total_score = best_research_score
        all_matched = matched[dir_id]["academic"] + matched[dir_id]["colloquial"]
    elif tag:
        # 研究方向不够，但有合规会议/征稿标签 → 归入会议/征稿独立类别
        dir_id = "dir4_conference" if tag == "🎤 会议" else "dir5_cfp"
        total_score = 6
    elif is_conf or is_cfp:
        # 会议/征稿但不满足地学保留条件 → 过滤
        return "other", "low", []
    else:
        return "other", "low", []

    # === info_types 附加标签（团队推介/课题组动态/文献解读） ===
    for it_id, it_data in info_types.items():
        it_kws = it_data.get("keywords", [])
        if any(k.lower() in text for k in it_kws if k):
            all_matched = [it_data.get("icon", "📌") + " " + it_data.get("name", it_id)] + all_matched
            break

    # === 等级判定 ===
    if total_score >= high_t:
        level = "high"
    elif total_score >= med_t:
        level = "medium"
    else:
        level = "low"

    # === 模糊降级（仅 dir1/2/3 之间，修复 B3 跨体系 bug） ===
    if dir_id in ("dir1_biomarker", "dir2_holocene", "dir3_carbon"):
        sorted_r = sorted(research_scores.values(), reverse=True)
        if len(sorted_r) >= 2 and sorted_r[0] > 0 and (sorted_r[0] - sorted_r[1]) <= 2:
            if level == "high":
                level = "medium"
            elif level == "medium":
                level = "low"

    if tag:
        all_matched = [tag] + all_matched

    return dir_id, level, all_matched


def parse_date(date_str):
    """解析日期字符串为 datetime.date 对象。

    支持格式: YYYY-MM-DD, YYYY-MM, YYYY, 相对时间(N小时前/N天前/昨天/刚刚)。
    """
    if not date_str:
        return None
    date_str = str(date_str).strip()
    # 1. 标准格式
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue
    # 2. 相对时间
    now = datetime.now().date()
    try:
        m = re.search(r'(\d+)\s*小时前', date_str)
        if m:
            return now - timedelta(hours=int(m.group(1)))
        m = re.search(r'(\d+)\s*天前', date_str)
        if m:
            return now - timedelta(days=int(m.group(1)))
        m = re.search(r'(\d+)\s*分钟前', date_str)
        if m:
            return now  # 分钟级，视为今天
        m = re.search(r'(\d+)\s*周前', date_str)
        if m:
            return now - timedelta(weeks=int(m.group(1)))
        if '刚刚' in date_str or '今天' in date_str:
            return now
        if '昨天' in date_str:
            return now - timedelta(days=1)
        if '前天' in date_str:
            return now - timedelta(days=2)
    except (ValueError, OSError):
        pass
    return None


def filter_by_date(results, date_start, date_end):
    """按时间范围过滤搜索结果。"""
    start = parse_date(date_start)
    end = parse_date(date_end)
    if not start and not end:
        return results
    filtered = []
    for item in results:
        pub_date = parse_date(item.get("publish_time", ""))
        if pub_date is None:
            filtered.append(item)  # 无日期保留
            continue
        if start and pub_date < start:
            continue
        if end and pub_date > end:
            continue
        filtered.append(item)
    return filtered


def fetch_article_body(link):
    """调用 sogou_weixin.py article 抓正文，返回正文文本或 None。"""
    if not link:
        return None
    try:
        # sogou_weixin.py 路径解析：脚本同级优先，回退本地绝对路径
        sogou_candidates = [
            os.path.join(_SCRIPT_DIR, "sogou_weixin.py"),
            "d:/CC Agent/tools/sogou_weixin.py",
        ]
        sogou_path = next((p for p in sogou_candidates if os.path.exists(p)), sogou_candidates[-1])
        cmd = [sys.executable, sogou_path, "article", link]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, encoding="utf-8")
        if result.returncode != 0:
            return None
        # 解析输出：跳过头部行，取正文
        lines = result.stdout.strip().split('\n')
        text_lines = []
        in_text = False
        for line in lines:
            if line.startswith(("标题:", "公众号:", "发布时间:", "链接:")):
                continue
            in_text = True
            text_lines.append(line)
        return "\n".join(text_lines).strip() if in_text else None
    except (subprocess.TimeoutExpired, Exception):
        return None


def generate_html(results, query_topic, date_start, date_end, keywords_config, max_body_fetch=50):
    """生成 HTML 报告（含选择性抓正文）。

    P0-4 修复：抓正文仅限 dir1/2/3 的 medium（会议/征稿不再触发抓正文），
    且受 max_body_fetch 上限约束。B2 修复：重判为 low 的文章过滤掉。
    """
    categorized = {dir_id: [] for dir_id in DIRECTIONS.keys()}
    categorized["other"] = []
    stats = {"high": 0, "medium": 0, "low": 0, "excluded": 0, "body_fetched": 0, "body_failed": 0, "body_skipped_dir": 0}
    body_fetch_count = 0
    RESEARCH_DIRS = ("dir1_biomarker", "dir2_holocene", "dir3_carbon")

    for item in results:
        title = item.get("title", "")
        summary = item.get("summary", "")
        account = item.get("account", "")

        dir_id, level, matched_keywords = calculate_relevance(
            title, summary, keywords_config, account=account)

        if level == "excluded":
            stats["excluded"] += 1
            continue
        if level == "low":
            stats["low"] += 1
            continue

        # === 选择性抓正文：仅 dir1/2/3 的 medium，受上限约束（P0-4） ===
        if level == "medium" and not item.get("text") and dir_id in RESEARCH_DIRS:
            if body_fetch_count < max_body_fetch:
                body = fetch_article_body(item.get("link", ""))
                body_fetch_count += 1
                if body:
                    stats["body_fetched"] += 1
                    # 用正文重新判定
                    new_dir, new_level, new_matched = calculate_relevance(
                        title, summary, keywords_config, account=account, full_text=body)
                    # B2 修复：重判为 low 或 excluded 则过滤
                    if new_level in ("excluded", "low"):
                        stats[new_level] += 1
                        continue
                    dir_id, level, matched_keywords = new_dir, new_level, new_matched
                    item["text"] = body
                else:
                    stats["body_failed"] += 1
                    item["body_fetch_failed"] = True
            else:
                stats["body_skipped_dir"] = stats.get("body_skipped_dir", 0) + 1
        elif level == "medium" and dir_id not in RESEARCH_DIRS:
            # 会议/征稿 medium 不抓正文，直接保留
            stats["body_skipped_dir"] = stats.get("body_skipped_dir", 0) + 1

        if dir_id is None:
            dir_id = "other"

        item_copy = item.copy()
        item_copy["direction"] = dir_id
        item_copy["relevance_level"] = level
        item_copy["matched_keywords"] = matched_keywords

        if dir_id in categorized:
            categorized[dir_id].append(item_copy)
        else:
            categorized["other"].append(item_copy)
        stats[level] = stats.get(level, 0) + 1

    # 按契合度+日期排序每个方向内（B4 修复：日期用 parse_date 解析后排序）
    level_order = {"high": 0, "medium": 1, "low": 2}
    for dir_id in categorized:
        categorized[dir_id].sort(key=lambda x: (
            level_order.get(x.get("relevance_level", "low"), 3),
            parse_date(x.get("publish_time", "")) or datetime(1970, 1, 1).date()), reverse=True)

    total = sum(len(v) for v in categorized.values())
    current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    dir_counts = {dir_id: len(categorized.get(dir_id, []))
                  for dir_id in list(DIRECTIONS.keys()) + ["other"]}

    html_parts = [
        '<!DOCTYPE html>', '<html lang="zh-CN">', '<head>',
        '<meta charset="UTF-8">', '<meta name="viewport" content="width=device-width, initial-scale=1.0">',
        f'<title>微信公众号检索报告 - {escape(query_topic)}</title>',
        '<style>', get_css(), '</style>', '</head>', '<body>', '<div class="container">',
        # 头部
        '<div class="header">', '<h1>📚 微信公众号学术检索报告</h1>', '<div class="meta">',
        f'<span>🔍 查询主题: <strong>{escape(query_topic)}</strong></span>',
        f'<span>📅 时间范围: <strong>{escape(str(date_start))} ~ {escape(str(date_end))}</strong></span>',
        f'<span>🕐 检索时间: <strong>{current_time}</strong></span>', '</div>', '<div class="stats">',
        f'<div class="stat-item">📊 共 {total} 条结果</div>',
        f'<div class="stat-item">⭐⭐⭐ 高契合 {stats["high"]} 条</div>',
        f'<div class="stat-item">⭐⭐ 中契合 {stats["medium"]} 条</div>',
        f'<div class="stat-item">🔬 抓正文重判 {stats["body_fetched"]} 条</div>',
        '</div>', '</div>',
        # 工具栏
        '<div class="toolbar">', '<span class="toolbar-label">方向筛选:</span>', '<div class="tab-group">',
        f'<button class="tab-btn active" data-tab="all">全部<span class="tab-count">({total})</span></button>',
    ]

    for dir_id, dir_info in DIRECTIONS.items():
        count = dir_counts.get(dir_id, 0)
        if count > 0:
            html_parts.append(
                f'<button class="tab-btn" data-tab="{dir_id}">'
                f'{dir_info["icon"]} {escape(dir_info["short_name"])}'
                f'<span class="tab-count">({count})</span></button>')
    if dir_counts.get("other", 0) > 0:
        html_parts.append(
            f'<button class="tab-btn" data-tab="other">📄 其他'
            f'<span class="tab-count">({dir_counts["other"]})</span></button>')

    html_parts.extend([
        '</div>', '<div class="sort-group">', '<span class="toolbar-label">排序:</span>',
        '<button class="sort-btn active" data-sort="relevance">按契合度</button>',
        '<button class="sort-btn" data-sort="date">按时间</button>',
        '</div>', '</div>',
    ])

    # 各方向区块
    for dir_id, dir_info in DIRECTIONS.items():
        articles = categorized.get(dir_id, [])
        if not articles:
            continue
        html_parts.append(f'''
        <div class="direction-section" data-dir="{dir_id}">
            <div class="direction-header">
                <div class="direction-icon" style="background:{dir_info["bg_color"]};color:{dir_info["color"]};">{dir_info["icon"]}</div>
                <div class="direction-title" style="color:{dir_info["color"]};">{escape(dir_info["name"])}</div>
                <div class="direction-count">{len(articles)} 篇</div>
            </div>
        ''')
        for article in articles:
            level = article.get("relevance_level", "low")
            level_class = f"{level}-relevance"
            level_num = {"high": 3, "medium": 2, "low": 1}.get(level, 0)
            level_text = {"high": "⭐⭐⭐ 高契合", "medium": "⭐⭐ 中契合"}.get(level, "⭐ 低契合")
            pub_date = article.get("publish_time", "")
            # B4 修复：将混合日期格式统一为 ISO 格式用于排序
            parsed_d = parse_date(pub_date)
            pub_date_sort = parsed_d.isoformat() if parsed_d else "1970-01-01"
            keywords_html = ""
            matched_kws = article.get("matched_keywords", [])
            if matched_kws:
                special_tags = [kw for kw in matched_kws if kw.startswith(("🎤", "📝", "🏆", "🔬", "📚", "📌"))]
                regular_kws = [kw for kw in matched_kws if not kw.startswith(("🎤", "📝", "🏆", "🔬", "📚", "📌"))]
                tags_html = ""
                if special_tags:
                    tags_html = "".join(
                        f'<span style="background:#FFE0B2;color:#E65100;padding:2px 8px;border-radius:4px;margin-right:6px;font-weight:500;">{escape(t)}</span>'
                        for t in special_tags)
                kws_html = "".join(f"<span>{escape(kw)}</span>" for kw in regular_kws[:5])
                keywords_html = f'<div class="keywords">{tags_html}{kws_html}</div>'
            body_preview = ""
            if article.get("text"):
                preview = escape(article["text"][:120].replace("\n", " "))
                body_preview = f'<div class="body-preview">📄 {preview}...</div>'
            elif article.get("body_fetch_failed"):
                body_preview = '<div class="body-preview" style="color:#999;">⚠️ 正文抓取失败（验证页）</div>'
            html_parts.append(f'''
            <div class="article-card {level_class}" data-relevance="{level_num}" data-date="{pub_date_sort}">
                <div class="article-title">
                    <a href="{escape(article.get("link", "#"))}" target="_blank">{escape(article.get("title", "无标题"))}</a>
                </div>
                <div class="article-meta">
                    <span class="relevance-badge {level_class}">{level_text}</span>
                    <span>📮 {escape(article.get("account", "未知公众号"))}</span>
                    <span>📅 {escape(pub_date)}</span>
                </div>
                {keywords_html}
                {body_preview}
            </div>
            ''')
        html_parts.append('</div>')

    # 其他/未分类
    other_articles = categorized.get("other", [])
    if other_articles:
        html_parts.append(f'''
        <div class="direction-section" data-dir="other">
            <div class="direction-header">
                <div class="direction-icon" style="background:#F5F5F5;color:#757575;">📄</div>
                <div class="direction-title" style="color:#757575;">其他/未分类</div>
                <div class="direction-count">{len(other_articles)} 篇</div>
            </div>
        ''')
        for article in other_articles:
            pub_date = article.get("publish_time", "")
            parsed_d = parse_date(pub_date)
            pub_date_sort = parsed_d.isoformat() if parsed_d else "1970-01-01"
            html_parts.append(f'''
            <div class="article-card low-relevance" data-relevance="1" data-date="{pub_date_sort}">
                <div class="article-title">
                    <a href="{escape(article.get("link", "#"))}" target="_blank">{escape(article.get("title", "无标题"))}</a>
                </div>
                <div class="article-meta">
                    <span class="relevance-badge low-relevance">未分类</span>
                    <span>📮 {escape(article.get("account", "未知公众号"))}</span>
                    <span>📅 {escape(pub_date)}</span>
                </div>
            </div>
            ''')
        html_parts.append('</div>')

    if total == 0:
        html_parts.append('''
        <div class="empty-state">
            <p style="font-size:48px;margin-bottom:16px;">😔</p>
            <p style="font-size:18px;margin-bottom:8px;">未找到相关结果</p>
            <p>建议调整关键词或扩大时间范围</p>
        </div>
        ''')

    # JavaScript
    html_parts.append('''
    <script>
    (function() {
        var tabBtns = document.querySelectorAll('.tab-btn');
        var sections = document.querySelectorAll('.direction-section');
        function showTab(tabId) {
            sections.forEach(function(s) {
                if (tabId === 'all') { s.classList.add('visible'); }
                else { s.classList.toggle('visible', s.getAttribute('data-dir') === tabId); }
            });
        }
        tabBtns.forEach(function(btn) {
            btn.addEventListener('click', function() {
                tabBtns.forEach(function(b) { b.classList.remove('active'); });
                btn.classList.add('active');
                showTab(btn.getAttribute('data-tab'));
            });
        });
        var sortBtns = document.querySelectorAll('.sort-btn');
        function sortCards(sortType) {
            sections.forEach(function(section) {
                var cards = Array.from(section.querySelectorAll('.article-card'));
                cards.sort(function(a, b) {
                    if (sortType === 'relevance') {
                        return parseInt(b.getAttribute('data-relevance') || '0') - parseInt(a.getAttribute('data-relevance') || '0');
                    } else {
                        return (b.getAttribute('data-date') || '').localeCompare(a.getAttribute('data-date') || '');
                    }
                });
                cards.forEach(function(card) { section.appendChild(card); });
            });
        }
        sortBtns.forEach(function(btn) {
            btn.addEventListener('click', function() {
                sortBtns.forEach(function(b) { b.classList.remove('active'); });
                btn.classList.add('active');
                sortCards(btn.getAttribute('data-sort'));
            });
        });
        showTab('all');
    })();
    </script>
    ''')

    html_parts.extend(['</div>', '</body>', '</html>'])
    return "\n".join(html_parts)


def get_css():
    """返回内嵌 CSS 样式。"""
    return '''
    * { margin: 0; padding: 0; box-sizing: border-box; }
    body {
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
        line-height: 1.6; color: #333; background: #f5f7fa; padding: 20px;
    }
    .container { max-width: 900px; margin: 0 auto; }
    .header {
        background: linear-gradient(135deg, #1976D2 0%, #1565C0 100%);
        color: white; padding: 32px; border-radius: 12px; margin-bottom: 24px;
        box-shadow: 0 4px 12px rgba(0,0,0,0.1);
    }
    .header h1 { font-size: 28px; margin-bottom: 16px; font-weight: 600; }
    .header .meta { font-size: 14px; opacity: 0.95; display: flex; flex-wrap: wrap; gap: 8px 20px; }
    .stats { display: flex; gap: 12px; margin-top: 20px; flex-wrap: wrap; }
    .stat-item { background: rgba(255,255,255,0.2); padding: 8px 16px; border-radius: 20px; font-size: 14px; }
    .toolbar {
        background: white; border-radius: 12px; padding: 16px 20px; margin-bottom: 20px;
        box-shadow: 0 2px 8px rgba(0,0,0,0.05); display: flex; flex-wrap: wrap; gap: 12px; align-items: center;
    }
    .toolbar-label { font-size: 13px; color: #888; font-weight: 500; }
    .tab-group { display: flex; gap: 6px; flex-wrap: wrap; flex: 1; }
    .tab-btn {
        padding: 6px 14px; border-radius: 20px; border: 1px solid #e0e0e0; background: white;
        color: #555; font-size: 13px; cursor: pointer; transition: all 0.2s ease; white-space: nowrap;
    }
    .tab-btn:hover { border-color: #1976D2; color: #1976D2; }
    .tab-btn.active { background: #1976D2; color: white; border-color: #1976D2; }
    .tab-btn .tab-count { font-size: 11px; opacity: 0.8; margin-left: 4px; }
    .sort-group { display: flex; gap: 4px; align-items: center; }
    .sort-btn {
        padding: 5px 12px; border-radius: 6px; border: 1px solid #e0e0e0; background: white;
        color: #555; font-size: 12px; cursor: pointer; transition: all 0.2s ease;
    }
    .sort-btn:hover { border-color: #1976D2; color: #1976D2; }
    .sort-btn.active { background: #E3F2FD; color: #1565C0; border-color: #1565C0; }
    .direction-section {
        background: white; border-radius: 12px; padding: 24px; margin-bottom: 20px;
        box-shadow: 0 2px 8px rgba(0,0,0,0.05);
    }
    .direction-section[data-dir] { display: none; }
    .direction-section.visible { display: block; }
    .direction-header {
        display: flex; align-items: center; gap: 12px; margin-bottom: 20px;
        padding-bottom: 16px; border-bottom: 2px solid #f0f0f0;
    }
    .direction-icon { width: 40px; height: 40px; border-radius: 8px; display: flex; align-items: center; justify-content: center; font-size: 20px; }
    .direction-title { font-size: 20px; font-weight: 600; }
    .direction-count { margin-left: auto; background: #f0f0f0; padding: 4px 12px; border-radius: 12px; font-size: 14px; color: #666; }
    .article-card { border: 1px solid #e8eaed; border-radius: 8px; padding: 16px; margin-bottom: 12px; transition: all 0.2s ease; }
    .article-card:hover { border-color: #1976D2; box-shadow: 0 4px 12px rgba(25,118,210,0.1); transform: translateY(-2px); }
    .article-title { font-size: 16px; font-weight: 500; margin-bottom: 10px; line-height: 1.4; }
    .article-title a { color: #1976D2; text-decoration: none; }
    .article-title a:hover { text-decoration: underline; }
    .article-meta { display: flex; align-items: center; gap: 12px; font-size: 13px; color: #666; margin-bottom: 8px; flex-wrap: wrap; }
    .relevance-badge { display: inline-block; padding: 3px 10px; border-radius: 12px; font-size: 12px; font-weight: 500; }
    .high-relevance { background: #E8F5E9; color: #2E7D32; }
    .medium-relevance { background: #FFF8E1; color: #F57F17; }
    .low-relevance { background: #F5F5F5; color: #757575; }
    .keywords { font-size: 12px; color: #888; margin-top: 8px; }
    .keywords span { background: #f0f0f0; padding: 2px 8px; border-radius: 4px; margin-right: 6px; display: inline-block; margin-bottom: 4px; }
    .body-preview { font-size: 12px; color: #555; margin-top: 8px; padding: 8px; background: #f9f9f9; border-radius: 4px; line-height: 1.5; }
    .empty-state { text-align: center; padding: 60px 20px; color: #999; background: white; border-radius: 12px; }
    @media (max-width: 600px) {
        body { padding: 12px; }
        .header { padding: 24px 20px; }
        .header h1 { font-size: 22px; }
        .direction-section { padding: 16px; }
        .article-card { padding: 14px; }
        .toolbar { padding: 12px; }
    }
    '''


def main():
    """主函数：从 JSON 搜索结果生成 HTML 报告。"""
    import argparse
    parser = argparse.ArgumentParser(description="生成微信公众号检索 HTML 报告（v3.2）")
    parser.add_argument("--query", required=True, help="查询主题")
    parser.add_argument("--date-start", required=True, help="起始日期")
    parser.add_argument("--date-end", required=True, help="结束日期")
    parser.add_argument("--output", required=True, help="输出文件路径")
    parser.add_argument("--input", help="输入 JSON 文件路径（默认从 stdin）")
    parser.add_argument("--max-body-fetch", type=int, default=50, help="抓正文上限（默认 50）")
    args = parser.parse_args()

    if args.input:
        with open(args.input, "r", encoding="utf-8") as f:
            data = json.load(f)
    else:
        import io
        utf8_stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")
        data = json.load(utf8_stdin)

    if isinstance(data, dict) and "results" in data:
        results = data["results"]
    else:
        results = data

    results = filter_by_date(results, args.date_start, args.date_end)
    keywords_config = load_keywords_config()
    html = generate_html(results, args.query, args.date_start, args.date_end, keywords_config, max_body_fetch=args.max_body_fetch)
    os.makedirs(os.path.dirname(args.output), exist_ok=True)
    with open(args.output, "w", encoding="utf-8", errors="replace") as f:
        f.write(html)
    print(f"[OK] HTML report generated (v3.2): {args.output}")


if __name__ == "__main__":
    main()
