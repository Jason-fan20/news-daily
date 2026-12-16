#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Daily news briefing runner — thin wrapper around the vendored (patched) Claude Code skill
`news-aggregator-skill` (see skill/news-aggregator-skill/; upstream: github.com/cclank/news-aggregator-skill).

It fetches the configured source set, stores the raw JSON and a grouped raw Markdown
under reports/<YYYY-MM-DD>/, and writes status.json. The Chinese digest (daily.md) is
written afterwards by the Claude session that consumes this raw data.

Usage:
    python daily_brief.py [--date YYYY-MM-DD] [--limit 8] [--sources a,b,c] [--deep]

Exit code 0 when at least one source returned items; 2 when nothing came back.
No network credentials are used; nothing is sent anywhere (read-only fetch).
"""
import argparse
import collections
import datetime
import json
import os
import subprocess
import sys
import time

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_SCRIPTS = os.path.join(HERE, 'skill', 'news-aggregator-skill', 'scripts')
if not os.path.exists(os.path.join(SKILL_SCRIPTS, 'fetch_news.py')):
    SKILL_SCRIPTS = os.path.join(os.path.expanduser('~'), '.claude', 'skills', 'news-aggregator-skill', 'scripts')
FETCH = os.path.join(SKILL_SCRIPTS, 'fetch_news.py')
REPORTS = os.path.join(HERE, 'reports')

# (key, 中文名, 分区)
SOURCES = [
    ('hackernews', 'Hacker News', '科技开源'),
    ('github', 'GitHub Trending', '科技开源'),
    ('lobsters', 'Lobsters', '科技开源'),
    ('devto', 'Dev.to', '科技开源'),
    ('producthunt', 'Product Hunt', '科技开源'),
    ('infoq_cn', 'InfoQ 中文', '科技开源'),
    ('sspai', '少数派', '科技开源'),
    ('v2ex', 'V2EX', '科技开源'),
    ('ithome', 'IT之家', '科技开源'),
    ('qbitai', '量子位', 'AI 研究'),
    ('arxiv', 'arXiv cs.AI/CL/LG', 'AI 研究'),
    ('huggingface', 'HF Daily Papers', 'AI 研究'),
    ('aihot', 'AIHOT', 'AI 研究'),
    ('tldr_ai', 'TLDR AI', 'AI 研究'),
    ('import_ai', 'Import AI', 'AI 研究'),
    ('36kr', '36氪', '国内财经'),
    ('wallstreetcn', '华尔街见闻', '国内财经'),
    ('tencent', '腾讯新闻', '国内财经'),
    ('weibo', '微博热搜', '国内财经'),
    ('bbc_top', 'BBC Top News', '国际'),
    ('reuters', 'Reuters (Google News)', '国际'),
    ('chinese_hotlists', '中文热榜聚合', '消费热榜'),
    ('zhihu_hot', '知乎热榜', '消费热榜'),
]
DEFAULT_SOURCES = ','.join(k for k, _, _ in SOURCES)
NAME = {k: n for k, n, _ in SOURCES}
GROUP = {k: g for k, _, g in SOURCES}
GROUP_ORDER = ['AI 研究', '科技开源', '国内财经', '国际', '消费热榜']

# source name reported by the skill -> canonical 中文名
SKILL_NAME_TO_KEY = {
    'Hacker News': 'hackernews', 'GitHub Trending': 'github', 'Lobsters': 'lobsters', 'Dev.to': 'devto',
    'Product Hunt': 'producthunt', 'InfoQ 中文': 'infoq_cn', '少数派': 'sspai', 'V2EX': 'v2ex',
    'arXiv': 'arxiv', 'HF Papers': 'huggingface', 'AIHOT': 'aihot', 'TLDR AI': 'tldr_ai', 'Import AI': 'import_ai',
    '36Kr': '36kr', 'Wall Street CN': 'wallstreetcn', 'Tencent News': 'tencent', 'Weibo Hot Search': 'weibo',
    'BBC Top News': 'bbc_top', 'Reuters (Google News fallback)': 'reuters',
    '百度热搜': 'baidu', '头条热榜': 'toutiao', 'B站热门': 'bilibili', '贴吧热议': 'tieba', '澎湃热榜': 'thepaper',
    'IT之家': 'ithome', '量子位': 'qbitai', '知乎热榜': 'zhihu_hot',
}


def clip(s, n=220):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[: n - 1] + '…'


def run_fetch(sources, limit, deep, timeout=420):
    cmd = [sys.executable, FETCH, '--source', sources, '--limit', str(limit), '--no-save']
    if deep:
        cmd.append('--deep')
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    out = p.stdout.decode('utf-8', errors='replace')
    err = p.stderr.decode('utf-8', errors='replace')
    try:
        items = json.loads(out)
    except Exception as e:
        sys.stderr.write('fetch_news output is not JSON: %s\n%s\n' % (e, out[:500]))
        items = []
    return items, err, time.time() - t0


def build_raw_md(date_str, generated_at, items, counts):
    lines = ['# 每日资讯原始数据 · %s' % date_str, '',
             '生成时间：%s · 共 %d 条 · 来源：%d 个' % (generated_at, len(items), len(counts)), '']
    by_group = collections.defaultdict(list)
    for it in items:
        key = SKILL_NAME_TO_KEY.get(it.get('source', ''), it.get('source', '其他'))
        by_group[it.get('source_group') or GROUP.get(key, '其他')].append(it)
    for g in GROUP_ORDER + ['热榜聚合', '其他']:
        arr = by_group.get(g)
        if not arr:
            continue
        lines.append('## %s（%d 条）' % (g, len(arr)))
        lines.append('')
        cur = None
        for it in arr:
            src = it.get('source', '')
            if src != cur:
                cur = src
                lines.append('### %s' % src)
            title = clip(it.get('title'), 140)
            url = it.get('url', '')
            meta = []
            if it.get('time'):
                meta.append(str(it['time']))
            if it.get('heat'):
                meta.append('热度 ' + str(it['heat']))
            lines.append('- [%s](%s)%s' % (title, url, (' — ' + ' · '.join(meta)) if meta else ''))
            sm = clip(it.get('summary'), 200)
            if sm:
                lines.append('  - %s' % sm)
        lines.append('')
    return '\n'.join(lines) + '\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--limit', type=int, default=10)
    ap.add_argument('--sources', default=DEFAULT_SOURCES)
    ap.add_argument('--deep', action='store_true')
    ap.add_argument('--timeout', type=int, default=420)
    args = ap.parse_args()

    date_str = args.date or datetime.date.today().strftime('%Y-%m-%d')
    outdir = os.path.join(REPORTS, date_str)
    os.makedirs(outdir, exist_ok=True)

    if not os.path.exists(FETCH):
        sys.stderr.write('skill not installed: %s\n' % FETCH)
        return 3

    items, err, elapsed = run_fetch(args.sources, args.limit, args.deep, args.timeout)
    counts = collections.Counter(it.get('source', '?') for it in items)
    raw_md = build_raw_md(date_str, datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), items, counts)

    with open(os.path.join(outdir, 'raw.json'), 'w', encoding='utf-8') as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    with open(os.path.join(outdir, 'digest_raw.md'), 'w', encoding='utf-8') as f:
        f.write(raw_md)
    with open(os.path.join(outdir, 'fetch.err.log'), 'w', encoding='utf-8') as f:
        f.write(err[-4000:])

    # ---- keyword radar (Google News / HN search by topic) + cross-source clustering ----
    radar = []
    radar_err = ''
    try:
        import hot_radar
        radar = hot_radar.fetch_radar()
        with open(os.path.join(outdir, 'radar.json'), 'w', encoding='utf-8') as f:
            json.dump(radar, f, ensure_ascii=False, indent=1)
    except Exception as e:
        radar_err = '%s: %s' % (type(e).__name__, e)
        sys.stderr.write('[radar] failed: %s\n' % radar_err)
    # ---- NewsNow multi-platform hot lists (approach borrowed from TrendRadar / NewsNow) ----
    newsnow_stats, weighted = {}, []
    try:
        import newsnow_hot
        nn_items, newsnow_stats, weighted = newsnow_hot.fetch(date_str)
        nn_titles = {it.get('title') for it in nn_items}
        items = [it for it in items if it.get('title') not in nn_titles] + nn_items
        with open(os.path.join(outdir, 'newsnow.json'), 'w', encoding='utf-8') as f:
            json.dump({'stats': newsnow_stats, 'weighted_hits': weighted, 'items': nn_items}, f, ensure_ascii=False, indent=1)
    except Exception as e:
        sys.stderr.write('[newsnow] failed: %s: %s\n' % (type(e).__name__, e))
    # ---- X (Twitter) original posts: watched accounts + top replies (fxtwitter) ----
    xres = {}
    try:
        import x_watch
        xres = x_watch.run()
        with open(os.path.join(outdir, 'x_watch.json'), 'w', encoding='utf-8') as f:
            json.dump(xres, f, ensure_ascii=False, indent=1)
    except Exception as e:
        sys.stderr.write('[x_watch] failed: %s: %s\n' % (type(e).__name__, e))
    # ---- all-domain world radar (Google News topics x locales + international outlets + Google Trends) ----
    world = {}
    try:
        import world_radar
        world = world_radar.fetch_all()
        with open(os.path.join(outdir, 'world.json'), 'w', encoding='utf-8') as f:
            json.dump(world, f, ensure_ascii=False, indent=1)
    except Exception as e:
        sys.stderr.write('[world] failed: %s: %s\n' % (type(e).__name__, e))
    # ---- AI research / GitHub / paper hotspot radar ----
    aires = {}
    try:
        import ai_radar
        aires = ai_radar.fetch_all()
        with open(os.path.join(outdir, 'ai_radar.json'), 'w', encoding='utf-8') as f:
            json.dump(aires, f, ensure_ascii=False, indent=1)
    except Exception as e:
        sys.stderr.write('[ai_radar] failed: %s: %s\n' % (type(e).__name__, e))
    # ---- GitHub all-languages radar (trending per language + new repos + updates + releases) ----
    ghres = {}
    try:
        import github_radar
        ghres = github_radar.fetch_all(date_str=date_str)
        with open(os.path.join(outdir, 'github_radar.json'), 'w', encoding='utf-8') as f:
            json.dump(ghres, f, ensure_ascii=False, indent=1)
        with open(os.path.join(outdir, 'github_radar.md'), 'w', encoding='utf-8') as f:
            f.write(github_radar.render_gh(ghres))
    except Exception as e:
        sys.stderr.write('[github_radar] failed: %s: %s\n' % (type(e).__name__, e))
    # ---- Gmail read-only newsletter radar (allowlisted senders only; GET only, never sends) ----
    gmailres = {}
    try:
        import gmail_news
        gmailres = gmail_news.fetch_all(date_str=date_str)
        with open(os.path.join(outdir, 'gmail_news.json'), 'w', encoding='utf-8') as f:
            json.dump(gmailres, f, ensure_ascii=False, indent=1)
        with open(os.path.join(outdir, 'gmail_news.md'), 'w', encoding='utf-8') as f:
            f.write(gmail_news.render(gmailres))
    except Exception as e:
        sys.stderr.write('[gmail_news] failed: %s: %s\n' % (type(e).__name__, e))
    clusters = []
    try:
        import cluster as _cl
        clusters = _cl.build_clusters(items, radar)
        with open(os.path.join(outdir, 'hot_clusters.json'), 'w', encoding='utf-8') as f:
            json.dump(clusters, f, ensure_ascii=False, indent=1)
    except Exception as e:
        sys.stderr.write('[cluster] failed: %s: %s\n' % (type(e).__name__, e))

    requested = [s.strip() for s in args.sources.split(',') if s.strip()]
    got_keys = set()
    for it in items:
        got_keys.add(SKILL_NAME_TO_KEY.get(it.get('source', ''), it.get('source', '')))
    missing = [k for k in requested if k not in got_keys and k != 'chinese_hotlists']
    status = {
        'date': date_str,
        'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'elapsed_sec': round(elapsed, 1),
        'total': len(items),
        'per_source': dict(counts),
        'missing_source_keys': missing,
        'radar_items': len(radar),
        'newsnow_platforms': sum(1 for v in newsnow_stats.values() if v.get('n')),
        'newsnow_items': sum(v.get('n', 0) for v in newsnow_stats.values()),
        'newsnow_failed': [k for k, v in newsnow_stats.items() if not v.get('n')],
        'weighted_hits_top': [{'keyword': h['keyword'], 'weight': h['weight'], 'count': h['count']} for h in weighted[:8]],
        'x_watch_posts': len(xres.get('posts', [])),
        'x_watch_new': sum(1 for t in xres.get('posts', []) if t.get('is_new')),
        'x_watch_errors': xres.get('errors', {}),
        'world_items': len(world.get('items', [])),
        'world_trends': len(world.get('trends', [])),
        'world_domains': world.get('domains', {}),
        'world_errors': len(world.get('errors', {})),
        'ai_radar': aires.get('stats', {}),
        'ai_radar_errors': aires.get('errors', {}),
        'github_radar': ghres.get('stats', {}),
        'github_radar_errors': list(ghres.get('errors', {}).keys()),
        'gmail_news': gmailres.get('stats', {}),
        'gmail_news_errors': list(gmailres.get('errors', {}).keys()),
        'hot_clusters': len(clusters),
        'top_clusters': [{'label': c['label'], 'publishers': c['n_publishers'], 'score': c['score']} for c in clusters[:10]],
        'raw_json': os.path.join(outdir, 'raw.json'),
        'raw_md': os.path.join(outdir, 'digest_raw.md'),
    }
    # raw.json includes the appended NewsNow hot-list items (so render_daily / cluster __main__ see them)
    with open(os.path.join(outdir, 'raw.json'), 'w', encoding='utf-8') as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    with open(os.path.join(outdir, 'digest_raw.md'), 'w', encoding='utf-8') as f:
        f.write(build_raw_md(date_str, datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), items,
                             collections.Counter(it.get('source', '?') for it in items)))
    with open(os.path.join(outdir, 'status.json'), 'w', encoding='utf-8') as f:
        json.dump(status, f, ensure_ascii=False, indent=1)
    with open(os.path.join(HERE, 'status.json'), 'w', encoding='utf-8') as f:
        json.dump(status, f, ensure_ascii=False, indent=1)

    print('date=%s items=%d sources=%d elapsed=%.1fs missing=%s' % (
        date_str, len(items), len(counts), elapsed, ','.join(missing) or '-'))
    print('raw: %s' % os.path.join(outdir, 'digest_raw.md'))
    return 0 if items else 2


if __name__ == '__main__':
    sys.exit(main())
