#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WeChat comprehensive search v3.2.

改造（vs v3.1）：
- P1-6: 断点续传（每关键词完成即落盘 checkpoint，中断可续）
- P1-7: 日志分级（stdout 只留关键词级摘要，逐页明细写 log 文件）
- B5: URL 编码修复（urllib.parse.quote）
- 保留 v3.1 全部修复（P0-2~P0-5, B2, P1-8）

已知限制：
- 搜狗微信搜索不支持时间过滤（tsn/ft/ts/time 参数均无效），需依赖增量机制 + 客户端日期过滤
"""

import hashlib
import json
import logging
import math
import os
import random
import re
import sys
import time
from datetime import datetime
from urllib.parse import quote

from DrissionPage import ChromiumPage, ChromiumOptions

if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8')

# === 路径与参数（可移植：仓库相对路径优先，本地 d:/CC Agent 兜底） ===
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_LOCAL_MODE = os.path.exists("d:/CC Agent")  # 本机开发模式

def _resolve_config(rel_path):
    """配置文件解析：脚本同级仓库路径优先，回退本地绝对路径。"""
    p = os.path.join(_SCRIPT_DIR, rel_path)
    if os.path.exists(p):
        return p
    return f"d:/CC Agent/{rel_path}"

CONFIG_PATH = _resolve_config("paleosearch/data/weixin_keywords.json")
if not os.path.exists(CONFIG_PATH):
    CONFIG_PATH = _resolve_config("../config/weixin_keywords.json")

if _LOCAL_MODE:
    SEEN_FILE = "d:/CC Agent/outputs/weixin-search/seen_hashes.json"
    OUTPUT_BASE = "d:/CC Agent/outputs/weixin-search/comprehensive_results"
    LOG_DIR = "d:/CC Agent/outputs/weixin-search"
else:
    _OUT_DIR = os.path.join(_SCRIPT_DIR, "outputs")
    SEEN_FILE = os.path.join(_OUT_DIR, "seen_hashes.json")
    OUTPUT_BASE = os.path.join(_OUT_DIR, "comprehensive_results")
    LOG_DIR = _OUT_DIR

CHECKPOINT_FILE = os.path.join(LOG_DIR, "search_checkpoint.json")
# OUTPUT_JSON 在 main() 中根据运行模式动态生成，避免覆盖基线

MAX_PAGES_PER_KEYWORD = 100
MAX_EMPTY_TOLERANCE = 3
MAX_RETRIES = 2
BASE_DELAY = 2.0
ANTI_SCRAPING_DELAY = 15.0
# seen_hashes 容量上限（超过淘汰旧条目）
SEEN_CAP = 50000


# === 日志分级（P1-7） ===
def setup_logging(log_file=None):
    """配置双通道日志：stdout 只留关键词级摘要，逐页明细写 log 文件。"""
    logger = logging.getLogger("weixin_search")
    logger.setLevel(logging.DEBUG)
    # stdout handler: INFO 及以上（关键词级摘要）
    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    sh.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(sh)
    # file handler: DEBUG（逐页明细）
    if log_file:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8", mode="a")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%H:%M:%S"))
        logger.addHandler(fh)
    return logger


# === 断点续传（P1-6） ===
def load_checkpoint():
    """加载断点续传信息。"""
    if not os.path.exists(CHECKPOINT_FILE):
        return None
    try:
        with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_checkpoint(keyword_idx, results, seen_data, stats):
    """保存断点：当前关键词索引 + 累计结果 + seen + stats。"""
    os.makedirs(os.path.dirname(CHECKPOINT_FILE), exist_ok=True)
    cp = {
        "last_completed_idx": keyword_idx,
        "results": results,
        "seen_entries": seen_data.get("entries", {}),
        "stats": stats,
        "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
        json.dump(cp, f, ensure_ascii=False)


# === 配置加载 ===
def load_search_config():
    """从 weixin_keywords.json 加载配置。"""
    if not os.path.exists(CONFIG_PATH):
        print(f"[FATAL] 配置不存在: {CONFIG_PATH}")
        sys.exit(1)
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def collect_queries(config):
    """收集所有搜索词，每条带来源方向标签。"""
    queries = []
    for dir_id, d in config.get("directions", {}).items():
        for q in d.get("search_queries", []):
            queries.append((q, dir_id))
        for q in d.get("standalone_queries", []):
            queries.append((q, dir_id))
    for it_id, it in config.get("info_types", {}).items():
        for q in it.get("queries", []):
            queries.append((q, it_id))
    return queries


# === 增量指纹 ===
def fingerprint(title, link=None):
    """SHA256(title)。v3.1 修复 B1：搜狗 link 含唯一 token，拼接 link 导致同一文章两次指纹必不同，增量形同虚设。"""
    return hashlib.sha256((title or "").strip().encode("utf-8")).hexdigest()


def load_seen_hashes():
    """加载已读指纹库。"""
    if not os.path.exists(SEEN_FILE):
        return {"entries": {}, "stats": {"runs_count": 0, "unique_total": 0}}
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"entries": {}, "stats": {"runs_count": 0, "unique_total": 0}}


def save_seen_hashes(data):
    """保存指纹库，超容量淘汰旧条目。"""
    os.makedirs(os.path.dirname(SEEN_FILE), exist_ok=True)
    entries = data.get("entries", {})
    if len(entries) > SEEN_CAP:
        # 按 first_seen 升序淘汰最旧的
        sorted_items = sorted(entries.items(), key=lambda x: x[1].get("first_seen", ""))
        for k, _ in sorted_items[:len(entries) - SEEN_CAP]:
            del entries[k]
        data["entries"] = entries
    data["last_run"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    stats = data.get("stats", {})
    stats["unique_total"] = len(entries)
    stats["runs_count"] = stats.get("runs_count", 0) + 1
    data["stats"] = stats
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# === 浏览器与搜索（反爬逻辑沿用 v2.1） ===
def setup_edge():
    """启动 Edge 浏览器。"""
    edge_paths = [
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    ]
    co = ChromiumOptions()
    for path in edge_paths:
        if os.path.exists(path):
            co.set_browser_path(path)
            break
    co.set_argument('--disable-blink-features=AutomationControlled')
    return ChromiumPage(co)


def get_total_count(page):
    """提取搜狗结果总数。"""
    try:
        html = page.html
        match = re.search(r'找到[约]?([\d,]+)条', html)
        if match:
            return int(match.group(1).replace(',', ''))
    except Exception:
        pass
    return None


def get_articles(page):
    """提取当前页文章元素。"""
    articles = page.eles('css:ul.news-list > li', timeout=5)
    if not articles:
        articles = page.eles('css:.news-list li', timeout=5)
    return articles


def extract_article(article):
    """提取单篇文章信息。"""
    try:
        title_ele = article.ele('css:h3 a', timeout=2)
        account_ele = article.ele('css:span.all-time-y2', timeout=2)
        date_ele = article.ele('css:span.s2', timeout=2)
        summary_ele = article.ele('css:p.txt-info', timeout=2)
        link_ele = article.ele('css:h3 a', timeout=2)

        title = title_ele.text if title_ele else ""
        account = account_ele.text if account_ele else ""
        date = date_ele.text if date_ele else ""
        summary = summary_ele.text if summary_ele else ""
        link = link_ele.attr('href') if link_ele else ""
        if link and not link.startswith('http'):
            link = 'https://weixin.sogou.com' + link

        return {
            'title': title, 'account': account, 'publish_time': date,
            'summary': summary, 'link': link, 'real_url': ''
        }
    except Exception:
        return None


def is_antispider_page(page):
    """检测反爬页面。"""
    try:
        html = page.html.lower()
        url = page.url.lower()
        return ('antispider' in html or 'antispider' in url or
                'verify' in html or 'captcha' in html)
    except Exception:
        return False


def search_keyword(page, query, stats, max_pages=None, logger=None):
    """单关键词搜索（健壮翻页）。返回 (results, last_page, success)。"""
    if max_pages is None:
        max_pages = MAX_PAGES_PER_KEYWORD
    results = []
    local_titles = set()  # 本关键词已见标题（检测搜狗重复返回）
    consecutive_empty = 0
    consecutive_dup = 0
    page_num = 0
    target_pages = max_pages

    while page_num < target_pages:
        page_num += 1
        # B5: URL 编码
        encoded_query = quote(query)
        url = f'https://weixin.sogou.com/weixin?type=2&query={encoded_query}&page={page_num}'
        if logger:
            logger.debug(f"[{query}] 请求第 {page_num} 页: {url[:100]}...")

        page_success = False
        for retry in range(MAX_RETRIES + 1):
            try:
                page.get(url)
                time.sleep(BASE_DELAY + random.uniform(0.5, 1.5))

                if is_antispider_page(page):
                    if retry < MAX_RETRIES:
                        wait_time = ANTI_SCRAPING_DELAY * (retry + 1)
                        if logger: logger.debug(f"[{query}] [反爬] 等待 {wait_time}s 重试 ({retry+1}/{MAX_RETRIES})")
                        time.sleep(wait_time)
                        continue
                    else:
                        if logger: logger.info(f"      [反爬] 多次失败，跳过第 {page_num} 页")
                        break

                if page_num == 1:
                    total_count = get_total_count(page)
                    if total_count is not None:
                        target_pages = min(math.ceil(total_count / 10), max_pages)
                        if logger: logger.info(f"      [总数] 约 {total_count:,} 条，预计 {target_pages} 页")
                    else:
                        if logger: logger.debug(f"[{query}] [总数] 未找到，用上限 {max_pages} 页")

                articles = get_articles(page)
                count = len(articles)

                if count > 0:
                    page_new = 0
                    for art in articles:
                        info = extract_article(art)
                        if info and info['title']:
                            if info['title'] not in local_titles:
                                local_titles.add(info['title'])
                                results.append(info)
                                page_new += 1
                    stats['total_articles'] += count
                    consecutive_empty = 0
                    if page_new == 0:
                        # 整页都是已见标题（搜狗反爬返回重复内容）
                        consecutive_dup += 1
                        if logger: logger.debug(f"[{query}] 第 {page_num} 页: {count} 条（全部重复，重复 {consecutive_dup}/{MAX_EMPTY_TOLERANCE}）")
                        if consecutive_dup >= MAX_EMPTY_TOLERANCE:
                            if logger: logger.info(f"      连续 {consecutive_dup} 页全重复，停止")
                            return results, page_num - 1, True
                    else:
                        consecutive_dup = 0
                        if logger: logger.debug(f"[{query}] 第 {page_num} 页: {count} 条 (新 {page_new}, 累计: {len(results)})")
                    page_success = True
                    break
                else:
                    consecutive_empty += 1
                    if consecutive_empty >= MAX_EMPTY_TOLERANCE:
                        if logger: logger.info(f"      连续 {consecutive_empty} 页为空，停止")
                        return results, page_num - 1, True
                    elif retry < MAX_RETRIES:
                        wait_time = 5 * (retry + 1)
                        if logger: logger.debug(f"[{query}] [空页] {consecutive_empty}/{MAX_EMPTY_TOLERANCE}, 等 {wait_time}s 重试")
                        time.sleep(wait_time)
                        continue
                    else:
                        if logger: logger.debug(f"[{query}] [空页] 重试失败计为空 ({consecutive_empty}/{MAX_EMPTY_TOLERANCE})")
                        break

            except Exception as e:
                if retry < MAX_RETRIES:
                    if logger: logger.debug(f"[{query}] [错误] {e}, 重试 ({retry+1}/{MAX_RETRIES})")
                    time.sleep(5)
                    continue
                else:
                    if logger: logger.info(f"      [错误] 多次失败: {e}")
                    break

        if consecutive_empty >= MAX_EMPTY_TOLERANCE:
            return results, page_num - 1, True

    return results, page_num, True


def main():
    incremental = '--incremental' in sys.argv
    smoke = '--smoke' in sys.argv
    resume = '--resume' in sys.argv

    # --max-pages N：每关键词最大翻页数（冒烟默认 2，正常默认 MAX_PAGES_PER_KEYWORD）
    max_pages = MAX_PAGES_PER_KEYWORD
    if '--max-pages' in sys.argv:
        try:
            idx = sys.argv.index('--max-pages')
            max_pages = int(sys.argv[idx + 1])
        except (IndexError, ValueError):
            pass
    if smoke and '--max-pages' not in sys.argv:
        max_pages = 2

    # --log-file PATH: 逐页明细日志（P1-7）
    run_ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_tag = "smoke" if smoke else ("incr" if incremental else "full")
    default_log = os.path.join(LOG_DIR, f"search_{run_tag}_{run_ts_tag}.log")
    log_file = default_log
    if '--log-file' in sys.argv:
        try:
            idx = sys.argv.index('--log-file')
            log_file = sys.argv[idx + 1]
        except IndexError:
            pass
    logger = setup_logging(log_file)

    print("=" * 70)
    print(f"WeChat Comprehensive Search v3.2  {'[增量模式]' if incremental else '[全新模式]'}{' [SMOKE]' if smoke else ''}{' [RESUME]' if resume else ''}")
    print(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"每关键词上限: {max_pages} 页 | log: {log_file}")
    print("=" * 70)

    config = load_search_config()
    queries = collect_queries(config)
    if smoke:
        queries = queries[:3]
        print(f"[SMOKE] 小规模冒烟：仅 {len(queries)} 关键词 × {max_pages} 页，无白名单爬取")

    # 断点续传（P1-6）
    start_idx = 0
    all_results = []
    seen_links = set()
    seen_titles = set()
    stats = {
        'total_articles': 0, 'keywords_searched': 0, 'total_pages': 0,
        'duplicates_removed': 0, 'incremental_skipped': 0,
    }
    new_count = 0
    skip_count = 0

    if resume:
        cp = load_checkpoint()
        if cp:
            start_idx = cp.get("last_completed_idx", 0) + 1
            all_results = cp.get("results", [])
            stats.update(cp.get("stats", {}))
            # 重建 seen_links/seen_titles
            for r in all_results:
                if r.get('link'): seen_links.add(r['link'])
                if r.get('title'): seen_titles.add(r['title'])
            # 合并 seen entries
            if incremental:
                seen = load_seen_hashes()
                seen["entries"].update(cp.get("seen_entries", {}))
            else:
                seen = {"entries": cp.get("seen_entries", {})}
            seen_set = set(seen.get("entries", {}).keys())
            print(f"[RESUME] 从第 {start_idx + 1} 个关键词继续（已完成 {start_idx}/{len(queries)}）")
        else:
            print("[RESUME] 无 checkpoint，从头开始")
            start_idx = 0

    if not resume:
        seen = load_seen_hashes() if incremental else {"entries": {}}
        seen_set = set(seen.get("entries", {}).keys())
        if incremental:
            print(f"\n已读指纹库: {len(seen_set)} 条")

    # 启动 Edge
    print("\n[1/4] 启动 Edge...")
    page = setup_edge()
    print("  [OK] Edge 已启动")

    # 登录检测
    print("\n[2/4] 检测登录状态...")
    page.get('https://weixin.sogou.com/weixin?type=2&query=test&page=1')
    time.sleep(3)
    login_btn = page.ele('#top_login', timeout=2)
    if login_btn:
        print("  [WARN] 未登录！请在 Edge 中点登录并扫码（等待最多 5 分钟）")
        for i in range(150):
            time.sleep(2)
            login_btn = page.ele('#top_login', timeout=0.5)
            if not login_btn:
                print(f"  [OK] 登录成功 ({(i+1)*2}s)")
                break
        else:
            print("  [FAIL] 登录超时")
            page.quit()
            return
    else:
        print("  [OK] 已登录")

    # 搜索
    remaining = len(queries) - start_idx
    print(f"\n[3/4] 搜索 {remaining} 个关键词（每词上限 {max_pages} 页）...")

    def process_results(results, source):
        nonlocal new_count, skip_count
        for r in results:
            link = r.get('link', '')
            title = r.get('title', '').strip()
            if (link and link in seen_links) or (title and title in seen_titles):
                stats['duplicates_removed'] += 1
                continue
            fp = fingerprint(title, link)
            if incremental and fp in seen_set:
                skip_count += 1
                stats['incremental_skipped'] += 1
                continue
            if link:
                seen_links.add(link)
            if title:
                seen_titles.add(title)
            r['search_keyword'] = source if isinstance(source, str) else ''
            r['direction_source'] = source if isinstance(source, str) else ''
            all_results.append(r)
            new_count += 1
            if incremental:
                seen["entries"][fp] = {
                    "title": title, "link": link,
                    "first_seen": datetime.now().strftime('%Y-%m-%d'),
                    "direction": source if isinstance(source, str) else '',
                }

    # 关键词搜索（带断点续传）
    for idx in range(start_idx, len(queries)):
        query, source = queries[idx]
        print(f"\n  [{idx+1}/{len(queries)}] 搜索: {query}  (来源: {source})")
        results, pages, success = search_keyword(page, query, stats, max_pages=max_pages, logger=logger)
        process_results(results, source)
        stats['total_pages'] += pages
        print(f"    本词新增: {new_count} (累计)")

        # 每关键词完成即保存 checkpoint
        save_checkpoint(idx, all_results, seen, stats)
        if logger:
            logger.debug(f"[checkpoint] 第 {idx+1} 词完成，累计 {len(all_results)} 条")

    # 保存最终结果（带运行标识，不覆盖基线）
    print(f"\n[4/4] 保存结果...")
    OUTPUT_JSON = f"{OUTPUT_BASE}_{run_tag}_{run_ts_tag}.json"
    output = {
        'query': 'comprehensive_search_v3.2',
        'search_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'mode': 'incremental' if incremental else 'full',
        'stats': stats,
        'count': len(all_results),
        'results': all_results,
    }
    os.makedirs(os.path.dirname(OUTPUT_JSON), exist_ok=True)
    with open(OUTPUT_JSON, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    if incremental:
        save_seen_hashes(seen)

    # 清理 checkpoint
    if os.path.exists(CHECKPOINT_FILE):
        os.remove(CHECKPOINT_FILE)

    # 摘要
    print("\n" + "=" * 70)
    print("  搜索完成 v3.2")
    print("=" * 70)
    print(f"  关键词: {len(queries)} | 每词上限: {max_pages} 页")
    print(f"  总页数: {stats['total_pages']}")
    print(f"  原始抓取(去重前): {stats['total_articles']}")
    print(f"  去重移除: {stats['duplicates_removed']}")
    if incremental:
        print(f"  增量跳过(已读): {stats['incremental_skipped']}")
    print(f"  本次新增: {new_count}")
    print(f"  结果保存: {OUTPUT_JSON}")
    print(f"  日志文件: {log_file}")
    print("=" * 70)

    page.quit()


if __name__ == "__main__":
    main()
