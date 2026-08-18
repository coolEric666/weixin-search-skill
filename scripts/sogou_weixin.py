#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""搜狗微信搜索本地工具（Python 标准库实现，零第三方依赖）。

子命令：
  search <query> [--page N] [--max N] [--no-resolve]
      搜索微信公众号文章，默认解析每条结果的真实链接（mp.weixin.qq.com）。
      输出 JSON（stdout）。
  article <url>
      抓取文章全文。url 可为 mp.weixin.qq.com 链接或搜狗 /link 跳转链接（自动解析）。

原理（2026-08-15 实测破译）：
  1. 搜狗微信搜索页无 Cookie 也可访问，但 /link 跳转接口有反爬：无会话直接弹验证码页。
  2. 先访问首页拿 SUID、再访问搜索页拿 SNUID，随后带 Cookie 访问 /link 即返回 200。
  3. /link 页把真实链接拆成若干字符串碎片（url += '...'），按顺序拼接即可还原，
     无需执行 JS；同时页面会触发一个 approve 埋点请求（照做以模仿浏览器）。
  4. 带 Referer: https://weixin.sogou.com/ 抓取还原出的 mp.weixin.qq.com 链接即可得全文。

限制：搜狗接口有反爬，请求间已加随机延时，请勿高频使用；接口变更可能导致失效。
部分文章命中微信服务端「扫一扫继续阅读」验证（正文不在页面 HTML 中，换微信 UA 亦无效），
属微信侧防护，此类文章仅能拿到标题/摘要/公众号名。
"""

import argparse
import html as html_mod
import http.cookiejar
import json
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')
HOME = 'https://weixin.sogou.com/'
SEARCH = 'https://weixin.sogou.com/weixin?type=2&query={q}&page={p}'


def _new_opener():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.addheaders = [('User-Agent', UA)]
    return op


def _warm_session(op):
    """首页拿 SUID，搜索页拿 SNUID。"""
    op.open(HOME, timeout=30)


def _get(op, url, referer=None, timeout=30):
    headers = {}
    if referer:
        headers['Referer'] = referer
    req = urllib.request.Request(url, headers=headers)
    return op.open(req, timeout=timeout)


def _strip_tags(s):
    """去 HTML 标签及搜狗高亮标记，还原文本。"""
    s = re.sub(r'<!--red_beg-->|<!--red_end-->', '', s)
    s = re.sub(r'<[^>]+>', '', s)
    return html_mod.unescape(s).strip()


def _epoch_to_str(epoch):
    try:
        return time.strftime('%Y-%m-%d', time.localtime(int(epoch)))
    except (ValueError, OSError):
        return ''


def search(op, query, page=1):
    """返回一页搜索结果列表：[{title, summary, account, publish_time, link}]。"""
    url = SEARCH.format(q=urllib.parse.quote(query), p=page)
    html = _get(op, url).read().decode('utf-8', 'ignore')
    results = []
    for li in re.findall(r'<li id="sogou_vr_\d+_box_\d+"[^>]*>(.*?)</li>', html, re.S):
        m_h3 = re.search(r'<h3>(.*?)</h3>', li, re.S)
        if not m_h3:
            continue
        m_link = re.search(r'href="(/link\?url=[^"]+)"', m_h3.group(1))
        if not m_link:
            continue
        link = HOME.rstrip('/') + m_link.group(1).replace('&amp;', '&')
        m_sum = re.search(r'<p class="txt-info"[^>]*>(.*?)</p>', li, re.S)
        m_acc = re.search(r'<span class="all-time-y2">(.*?)</span>', li, re.S)
        m_time = re.search(r"timeConvert\('(\d+)'\)", li)
        results.append({
            'title': _strip_tags(m_h3.group(1)),
            'summary': _strip_tags(m_sum.group(1)) if m_sum else '',
            'account': _strip_tags(m_acc.group(1)) if m_acc else '',
            'publish_time': _epoch_to_str(m_time.group(1)) if m_time else '',
            'link': link,
            'real_url': '',
        })
    return results


def resolve_link(op, link):
    """解析搜狗 /link 跳转链接为 mp.weixin.qq.com 真实链接。

    带 Cookie 会话访问 /link，按顺序拼接页面 JS 中的字符串碎片还原真实 URL。
    若命中反爬验证码页则返回 None。
    """
    body = _get(op, link, referer=SEARCH.split('?')[0]).read().decode('utf-8', 'ignore')
    if 'antispider' in body or '验证码' in body:
        return None
    frags = re.findall(r"url \+= '([^']*)';", body)
    if not frags:
        return None
    # 模仿浏览器触发 approve 埋点
    m_app = re.search(r"\(new Image\(\)\)\.src = '([^']+)'", body)
    if m_app:
        try:
            _get(op, m_app.group(1).replace('&amp;', '&'), timeout=15)
        except urllib.error.URLError:
            pass
    return ''.join(frags).replace('@', '')


def resolve_with_retry(op, query, link):
    """解析失败时重暖会话并重试一次。"""
    for attempt in range(2):
        real = resolve_link(op, link)
        if real:
            return real
        if attempt == 0:
            _warm_session(op)
            op.open(SEARCH.format(q=urllib.parse.quote(query), p=1), timeout=30)
        time.sleep(random.uniform(1.0, 2.0))
    return ''


class _TextExtractor(HTMLParser):
    """提取 HTML 纯文本，块级标签转为换行。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1
        elif tag in ('p', 'br', 'section', 'li', 'h1', 'h2', 'h3', 'h4',
                     'blockquote', 'div', 'tr', 'figure'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = max(0, self.skip - 1)
        elif tag in ('p', 'section', 'li', 'h1', 'h2', 'h3', 'h4',
                     'blockquote', 'div', 'tr', 'figure'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

    def text(self):
        txt = ''.join(self.parts)
        txt = re.sub(r'[ \t]+', ' ', txt)
        txt = re.sub(r'\n\s*\n+', '\n\n', txt)
        return txt.strip()


def _extract_div(html, id_):
    """按标签嵌套深度提取 div 内容（js_content 内部有嵌套 div）。"""
    start = html.find(f'id="{id_}"')
    if start < 0:
        return ''
    start = html.rfind('<div', 0, start)
    depth = 0
    i = start
    while i < len(html):
        nxt_open = html.find('<div', i + 1)
        nxt_close = html.find('</div>', i + 1)
        if nxt_close < 0:
            return ''
        if nxt_open >= 0 and nxt_open < nxt_close:
            depth += 1
            i = nxt_open
        else:
            depth -= 1
            if depth <= 0:
                return html[start:nxt_close]
            i = nxt_close
    return ''


def fetch_article(op, real_url):
    """抓取文章全文，返回 {title, account, publish_time, url, text}。"""
    body = _get(op, real_url, referer=HOME).read().decode('utf-8', 'ignore')

    title = ''
    m = re.search(r'<meta property="og:title" content="([^"]*)"', body)
    if m:
        title = html_mod.unescape(m.group(1)).strip()
    if not title:
        m = re.search(r"msg_title\s*=\s*['\"]([^'\"]+)['\"]", body)
        if m:
            title = m.group(1).strip()

    account = ''
    m = re.search(r'<meta property="og:article:author" content="([^"]*)"', body)
    if m:
        account = html_mod.unescape(m.group(1)).strip()
    if not account:
        m = re.search(r"nickname\s*=\s*[\"']([^\"']+)[\"']", body)
        if m:
            account = m.group(1).strip()

    publish_time = ''
    m = re.search(r"createTime\s*=\s*['\"](\d+)['\"]", body)
    if not m:
        m = re.search(r"var ct\s*=\s*['\"](\d+)['\"]", body)
    if m:
        publish_time = _epoch_to_str(m.group(1))

    content_html = _extract_div(body, 'js_content')
    if not content_html:
        content_html = body
    parser = _TextExtractor()
    parser.feed(content_html)
    text = parser.text()

    return {'title': title, 'account': account,
            'publish_time': publish_time, 'url': real_url, 'text': text}


def _find_real(op, query, link):
    """根据链接类型拿到真实链接。"""
    if 'mp.weixin.qq.com' in link:
        return link
    if 'weixin.sogou.com/link' in link:
        return resolve_with_retry(op, query, link)
    return ''


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser(description='搜狗微信搜索本地工具')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_s = sub.add_parser('search', help='搜索公众号文章')
    p_s.add_argument('query')
    p_s.add_argument('--page', type=int, default=1)
    p_s.add_argument('--max', type=int, default=10,
                     help='解析真实链接的最大条数（默认 10）')
    p_s.add_argument('--no-resolve', action='store_true',
                     help='跳过真实链接解析（快，但 real_url 为空）')

    p_a = sub.add_parser('article', help='抓取文章全文')
    p_a.add_argument('url')

    args = ap.parse_args()
    op = _new_opener()
    _warm_session(op)

    if args.cmd == 'search':
        results = search(op, args.query, args.page)
        if not args.no_resolve:
            for i, r in enumerate(results):
                if i >= args.max:
                    break
                r['real_url'] = _find_real(op, args.query, r['link'])
                time.sleep(random.uniform(0.8, 1.6))
        print(json.dumps({'query': args.query, 'page': args.page,
                          'count': len(results), 'results': results},
                         ensure_ascii=False, indent=2))
    else:
        real = _find_real(op, '', args.url)
        if not real:
            print(json.dumps({'error': '链接解析失败（可能触发反爬或链接已过期）'},
                             ensure_ascii=False))
            sys.exit(1)
        art = fetch_article(op, real)
        print(f"标题: {art['title']}")
        print(f"公众号: {art['account']}")
        print(f"发布时间: {art['publish_time']}")
        print(f"链接: {art['url']}")
        print()
        print(art['text'])


if __name__ == '__main__':
    main()
