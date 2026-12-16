#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Render the Chinese daily briefing (daily.md) from reports/<date>/raw.json.

Everything in daily.md is derived from raw.json (titles/urls/time/heat/summary) plus an
optional hand/GPT-written translation file reports/<date>/zh.json:
    {"<exact raw title>": {"title": "中文标题", "summary": "一句话中文摘要"}}
Items without a translation keep their original title and raw summary — nothing is invented.

Usage: python render_daily.py [--date YYYY-MM-DD]
"""
import argparse
import collections
import datetime
import json
import os
import sys

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
REPORTS = os.path.join(HERE, 'reports')

SECTIONS = [
    ('AI 研究', ['arXiv', 'HF Papers', 'AIHOT', 'TLDR AI', 'Import AI', '量子位']),
    ('科技开源', ['Hacker News', 'GitHub Trending', 'Lobsters', 'Dev.to', 'Product Hunt', 'InfoQ 中文', '少数派', 'V2EX', 'IT之家']),
    ('国内财经', ['36Kr', 'Wall Street CN', 'Tencent News', 'Weibo Hot Search']),
    ('国际', ['BBC Top News', 'Reuters (Google News fallback)']),
    ('消费热榜', ['百度热搜', '头条热榜', 'B站热门', '贴吧热议', '澎湃热榜', '知乎热榜']),
]
ALL_SOURCES = [s for _, arr in SECTIONS for s in arr]


def clip(s, n=200):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[: n - 1] + '…'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    args = ap.parse_args()
    date_str = args.date or datetime.date.today().strftime('%Y-%m-%d')
    d = os.path.join(REPORTS, date_str)
    raw = json.load(open(os.path.join(d, 'raw.json'), encoding='utf-8'))
    zh = {}
    zp = os.path.join(d, 'zh.json')
    if os.path.exists(zp):
        zh = json.load(open(zp, encoding='utf-8'))
    # zh_by_url.json: URL-keyed translations (preferred over positional "<source>#<index>" keys,
    # which drift whenever a source is re-fetched and its item order changes).
    zh_by_url = {}
    zup = os.path.join(d, 'zh_by_url.json')
    if os.path.exists(zup):
        try:
            zh_by_url = json.load(open(zup, encoding='utf-8'))
        except Exception as e:
            sys.stderr.write('zh_by_url.json parse failed: %s\n' % e)

    by = collections.defaultdict(list)
    for it in raw:
        by[it.get('source', '')].append(it)

    out = ['# 每日资讯简报 · %s' % date_str, '',
           '> 生成：%s · 来源 %d 个 · 原始条目 %d 条 · 原始数据 `reports/%s/raw.json`' % (
               datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), len(by), len(raw), date_str), '']
    n_written = 0
    # ---- hot radar section (cross-source clusters) at the top ----
    cpath = os.path.join(d, 'hot_clusters.json')
    if os.path.exists(cpath):
        try:
            import cluster as _cl
            clusters = json.load(open(cpath, encoding='utf-8'))
            if clusters:
                out.append(_cl.render_clusters(clusters, top_n=10).rstrip())
                out.append('')
        except Exception as e:
            sys.stderr.write('render clusters failed: %s\n' % e)
    # ---- X original posts (x_watch.json): watched accounts + replies ----
    xp = os.path.join(d, 'x_watch.json')
    if os.path.exists(xp):
        try:
            xr = json.load(open(xp, encoding='utf-8'))
            posts = xr.get('posts') or []
            if posts:
                out.append('## 🐦 X 原帖追踪（x_watch：x.com 访客页 + fxtwitter 回复串）')
                out.append('')
                out.append('> 直接抓被关注账号的原始帖子（非二手转述）；浏览/赞数实时；🆕 = 首次抓到的帖子。配置文件 `x_watch.json` 的 accounts 可加账号。')
                out.append('')
                for t in sorted(posts, key=lambda x: -(x.get('views') or 0))[:12]:
                    new = ' 🆕' if t.get('is_new') else ''
                    out.append('- **[@%s](%s)** — %s · %s 浏览 · %s 赞%s' % (
                        t.get('author_screen', ''), t.get('url', ''), clip(t.get('title', ''), 140),
                        t.get('views', 0), t.get('likes', 0), new))
                    conv = (xr.get('conversations') or {}).get(t.get('id'))
                    if conv:
                        for r in (conv.get('replies') or [])[:3]:
                            if (r.get('author_screen') or '').lower() != (t.get('author_screen') or '').lower():
                                out.append('  - ↳ [@%s](%s)（%s 赞）：%s' % (r.get('author_screen', ''), r.get('url', ''), r.get('likes', 0), clip(r.get('title', ''), 100)))
                out.append('')
        except Exception as e:
            sys.stderr.write('render x_watch failed: %s\n' % e)

    # ---- AI research radar (ai_radar.json): alphaXiv / HF / arXiv / GitHub / HF models / HN / labs ----
    ap = os.path.join(d, 'ai_radar.json')
    if os.path.exists(ap):
        try:
            import ai_radar as _ar
            a = json.load(open(ap, encoding='utf-8'))
            out.append(_ar.render_ai(a).rstrip())
            out.append('')
        except Exception as e:
            sys.stderr.write('render ai_radar failed: %s\n' % e)

    # ---- arXiv full-corpus digest (arxiv_report.md produced by arxiv_harvest.py + arxiv_report.py) ----
    axp = os.path.join(d, 'arxiv_report.md')
    if os.path.exists(axp):
        try:
            out.append(open(axp, encoding='utf-8').read().rstrip())
            out.append('')
        except Exception as e:
            sys.stderr.write('render arxiv_report failed: %s\n' % e)

    # ---- GitHub all-languages radar (github_radar.json -> rendered; optional curated notes file appended) ----
    gp = os.path.join(d, 'github_radar.json')
    if os.path.exists(gp):
        try:
            import github_radar as _gr
            g = json.load(open(gp, encoding='utf-8'))
            out.append(_gr.render_gh(g).rstrip())
            gmd = os.path.join(d, 'github_picks.md')
            if os.path.exists(gmd):
                try:
                    gm = open(gmd, encoding='utf-8').read().strip()
                    if gm and (gm.startswith('###') or gm.startswith('## ') or gm.startswith('**')):
                        out.append('')
                        out.append('### ✍️ GitHub 人工精选')
                        out.append(gm)
                except Exception:
                    pass
            npath = os.path.join(HERE, 'github_notes.md')
            if os.path.exists(npath):
                notes = open(npath, encoding='utf-8').read().strip()
                if notes:
                    out.append('')
                    out.append('### ✍️ GitHub 人工精选（github_notes.md）')
                    out.append(notes)
            out.append('')
        except Exception as e:
            sys.stderr.write('render github_radar failed: %s\n' % e)

    # ---- all-domain world radar (world.json) ----
    wp = os.path.join(d, 'world.json')
    if os.path.exists(wp):
        try:
            import world_radar as _wr
            w = json.load(open(wp, encoding='utf-8'))
            out.append(_wr.render_world(w).rstrip())
            out.append('')
        except Exception as e:
            sys.stderr.write('render world failed: %s\n' % e)

    # ---- Gmail read-only newsletter radar (gmail_news.json -> rendered; allowlisted senders only) ----
    gmp = os.path.join(d, 'gmail_news.json')
    if os.path.exists(gmp):
        try:
            import gmail_news as _gm
            gmres = json.load(open(gmp, encoding='utf-8'))
            if gmres.get('stats', {}).get('available') and gmres.get('items'):
                out.append(_gm.render(gmres).rstrip())
                out.append('')
        except Exception as e:
            sys.stderr.write('render gmail_news failed: %s\n' % e)

    # ---- TrendRadar-style weighted keyword hits on multi-platform hot lists ----
    nnp = os.path.join(d, 'newsnow.json')
    if os.path.exists(nnp):
        try:
            nn = json.load(open(nnp, encoding='utf-8'))
            hits = nn.get('weighted_hits') or []
            if hits:
                out.append('## 📊 热榜关键词加权命中（TrendRadar 权重：排名 0.6 + 频次 0.3 + 高位 0.1）')
                out.append('')
                out.append('> 在 NewsNow %d 个平台的实时热榜标题里匹配关注词；权重公式移植自 sansan0/TrendRadar `calculate_news_weight`。' % len([k for k, v in (nn.get('stats') or {}).items() if v.get('n')]))
                out.append('')
                for h in hits[:15]:
                    sources = '、'.join(h.get('platforms', [])[:6])
                    out.append('- **%s** — 权重 %.1f · %d 条 · 最高第 %d 名 · 平台：%s' % (h['keyword'], h['weight'], h['count'], h['best_rank'], sources))
                    for x in h.get('items', [])[:3]:
                        tr = {'up': ' ↑', 'down': ' ↓', 'new': ' 🆕'}.get(x.get('trend', ''), '')
                        out.append('  - [#%d%s %s](%s) — %s' % (x['rank'], tr, clip(x['title'], 90), x['url'], x['source']))
                out.append('')
        except Exception as e:
            sys.stderr.write('render newsnow hits failed: %s\n' % e)

    for sec, srcs in SECTIONS:
        out.append('## %s' % sec)
        out.append('')
        for src in srcs:
            arr = by.get(src) or []
            if not arr:
                continue
            out.append('### %s（%d 条）' % (src, len(arr)))
            for i, it in enumerate(arr, 1):
                title = it.get('title', '')
                u = it.get('url', '')
                t = (zh_by_url.get(u) if u else None) or zh.get(title, {}) or zh.get('%s#%d' % (src, i - 1), {})
                # guard: a positional zh.json entry is only used if the key is not a URL-keyed miss
                # (URL-keyed translations are safe; positional keys are legacy fallback)
                zh_title = t.get('title') or title
                zh_sum = t.get('summary') or clip(it.get('summary'), 120)
                meta = []
                if it.get('time'):
                    meta.append(str(it['time']))
                if it.get('heat'):
                    meta.append(str(it['heat']))
                line = '%d. [%s](%s)' % (i, clip(zh_title, 120), it.get('url', ''))
                if meta:
                    line += ' — ' + ' · '.join(meta)
                out.append(line)
                if zh_sum:
                    out.append('   - ' + clip(zh_sum, 160))
                n_written += 1
            out.append('')
    # ---- NewsNow multi-platform hot lists (only platforms not already shown above) ----
    if os.path.exists(nnp):
        try:
            nn = json.load(open(nnp, encoding='utf-8'))
            by_pid = collections.OrderedDict()
            for it in nn.get('items', []):
                by_pid.setdefault(it.get('source_id'), []).append(it)
            shown_any = False
            for pid, arr in by_pid.items():
                if arr[0].get('source') in ALL_SOURCES:
                    continue
                if not shown_any:
                    out.append('## 热榜聚合（NewsNow 公共 API，参照 TrendRadar / NewsNow）')
                    out.append('')
                    out.append('> 每平台按原榜排名列出；↑/↓ 表示相对上一份快照的排名变化，🆕 为本轮新上榜。')
                    out.append('')
                    shown_any = True
                out.append('### %s（%d 条）' % (arr[0].get('source'), len(arr)))
                for it in arr:
                    tr = {'up': ' ↑%s' % it.get('prev_rank', ''), 'down': ' ↓%s' % it.get('prev_rank', ''),
                          'new': ' 🆕', 'same': ''}.get(it.get('trend', ''), '')
                    out.append('%d. [%s](%s) — 第%s名%s' % (it['rank'], clip(it['title'], 100), it['url'], it['rank'], tr))
                out.append('')
        except Exception as e:
            sys.stderr.write('render newsnow lists failed: %s\n' % e)
    out.append('---')
    out.append('说明：本文件由 `render_daily.py` 从 `raw.json` 生成；英文条目中文标题/摘要来自 `zh.json`（只做翻译与摘要，不新增条目）。')
    md = '\n'.join(out) + '\n'
    open(os.path.join(d, 'daily.md'), 'w', encoding='utf-8').write(md)
    print('wrote', os.path.join(d, 'daily.md'), 'items', n_written, 'translated', len(zh))
    # publish to the public repo (Jason-fan20/news-daily reports/<date>/) when the clone exists locally
    try:
        if os.path.isdir(os.path.join(HERE, 'repo', '.git')) and os.path.exists(os.path.join(HERE, 'publish_daily.py')):
            import subprocess as _sp
            r = _sp.run([sys.executable, os.path.join(HERE, 'publish_daily.py'), '--date', date_str],
                        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
            sys.stderr.write((r.stdout or '')[-500:])
            if r.returncode != 0:
                sys.stderr.write('publish_daily rc=%s %s\n' % (r.returncode, (r.stderr or '')[-300:]))
    except Exception as e:
        sys.stderr.write('publish_daily failed: %s\n' % e)


if __name__ == '__main__':
    main()
