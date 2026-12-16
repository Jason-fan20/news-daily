#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AI research / GitHub / paper hotspot radar for the daily news briefing.

Researcher requirement (2026-12-16): "特别是 ai 领域 research github paper 之类的这些的热点一个都不能漏掉".
The fixed feed only showed arXiv top-10 (one category mix), HF Daily top-10 (unsorted), HN top-10, GitHub
daily trending 10. This module widens it to every public AI-research hotspot surface (all read-only, no keys):

  1. alphaXiv  /papers/v3/feed?sort=Hot&interval=7 Days   — community hottest papers (visits/votes/stars)
     + sort=GitHub (papers with trending repos), sort=Likes, sort=Views, sort=Recent (3 Days)
  2. HuggingFace Daily Papers API (100 latest, sorted by upvotes; numComments; organization)
     + HF trending models / datasets / spaces (trendingScore)
  3. arXiv RSS (rss.arxiv.org/rss/<cat>) — cs.AI, cs.CL, cs.LG, cs.CV, cs.RO, stat.ML, cs.SD, cs.MA,
     cs.SE, cs.IR, cs.NE (announce_type new only, 1 day window) → keyword-weighted picks (see KW)
  4. GitHub: trending daily+weekly (HTML), fresh AI repos created in last 7d (Search API, topic:llm & topic:ai),
     plus hot AI repos by stars pushed this week
  5. Hacker News: front_page (Algolia tags=front_page) + AI keyword search (Algolia)
  6. Lab / industry research blogs RSS: OpenAI News, Google Research, DeepMind, Qwen, HF Blog, BAIR,
     MIT News AI, Microsoft Research, NVIDIA Blog, Import AI, TLDR AI, Jack Clark, Latent Space (AINews),
     Simon Willison; Anthropic news via Google News site:anthropic.com when:2d (no RSS)
  7. arXiv-sanity-lite is dead/JS -> skipped; OpenReview API 403 -> skipped; Reddit JSON 403 -> skipped;
     paperswithcode is HTML-only (no API) -> skipped.

Output reports/<date>/ai_radar.json {papers: {hottest, hf_daily, arxiv: {by_category, picked}},
  github: {trending_daily, trending_weekly, fresh, hot}, models: {trending, datasets, spaces},
  hn: {front_page, ai_search}, blogs: [...], stats, errors}
and render_ai() -> markdown block「🤖 AI 研究雷达（paper / GitHub / 模型 / 实验室）」.
"""
import collections
import concurrent.futures as cf
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36'
H = {'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.9'}
GH_H = {'User-Agent': UA, 'Accept': 'application/vnd.github+json'}

ARXIV_CATS = ['cs.AI', 'cs.CL', 'cs.LG', 'cs.CV', 'cs.RO', 'stat.ML', 'cs.SD', 'cs.MA', 'cs.SE', 'cs.IR', 'cs.NE']
# keyword weights for arXiv title/abstract (high-signal AI topics; missing a category is worse than a noisy pick)
KW = {
    'agent': 3, 'agents': 3, 'agentic': 3, 'tool use': 2, 'multi-agent': 3, 'reasoning': 2, 'rl': 1,
    'reinforcement learning': 2, 'verifiable reward': 3, 'test-time': 3, 'scaling law': 3, 'scaling laws': 3,
    'world model': 3, 'world models': 3, 'jepa': 3, 'diffusion': 2, 'flow matching': 2, 'llm': 1,
    'language model': 1, 'large language': 1, 'foundation model': 2, 'multimodal': 2, 'vlm': 2,
    'vision-language': 2, 'embodied': 3, 'robot': 2, 'robotics': 2, 'vla': 3, 'humanoid': 3,
    'manipulation': 2, 'benchmark': 1, 'dataset': 1, 'open-source': 2, 'open source': 2, 'pretraining': 2,
    'post-training': 3, 'distillation': 2, 'mixture of experts': 3, 'moe': 2, 'inference': 1, 'kernel': 1,
    'gpu': 1, 'efficient': 1, 'long context': 2, 'memory': 1, 'retrieval': 2, 'rag': 2, 'interpretability': 2,
    'alignment': 2, 'safety': 1, 'jailbreak': 2, 'evaluation': 1, 'code generation': 2, 'coding agent': 3,
    'computer use': 3, 'gui agent': 3, 'speech': 1, 'audio': 1, 'video generation': 2, 'image generation': 1,
    '3d': 1, 'gaussian': 1, 'safety': 1, 'medical': 1, 'biology': 1, 'protein': 1, 'math': 1,
    'state space': 2, 'mamba': 2, 'transformer': 1, 'attention': 1, 'sparse': 1, 'quantization': 1,
    'curriculum': 1, 'self-improvement': 3, 'self-play': 2, 'world action model': 3, 'vla': 3,
}
KW_RE = [(re.compile(r'(?<![a-z0-9])' + re.escape(k) + r'(?![a-z0-9])', re.I), w) for k, w in KW.items()]

LAB_BLOGS = [
    ('OpenAI News', 'https://openai.com/news/rss.xml'),
    ('Google Research', 'https://research.google/blog/rss/'),
    ('DeepMind', 'https://deepmind.google/blog/rss.xml'),
    ('Qwen Blog', 'https://qwenlm.github.io/blog/index.xml'),
    ('HF Blog', 'https://huggingface.co/blog/feed.xml'),
    ('BAIR', 'https://bair.berkeley.edu/blog/feed.xml'),
    ('MIT News AI', 'https://news.mit.edu/rss/topic/artificial-intelligence2'),
    ('Microsoft Research', 'https://www.microsoft.com/en-us/research/feed/'),
    ('NVIDIA Blog', 'https://blogs.nvidia.com/feed/'),
    ('Import AI', 'https://importai.substack.com/feed'),
    ('TLDR AI', 'https://tldr.tech/api/rss/ai'),
    ('Jack Clark', 'https://jack-clark.net/feed/'),
    ('Latent Space', 'https://www.latent.space/feed'),
    ('Simon Willison', 'https://simonwillison.net/atom/everything/'),
]


def _get(url, timeout=20, headers=None):
    req = urllib.request.Request(url, headers=headers or H)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _text(x):
    if x is None:
        return ''
    s = x.decode('utf-8', 'replace') if isinstance(x, bytes) else str(x)
    s = re.sub(r'<[^>]+>', ' ', s)
    s = html.unescape(s)
    return re.sub(r'\s+', ' ', s).strip()


def _parse_rss(raw, limit=None):
    """RSS item or Atom entry -> [{title,url,time,summary}]"""
    out = []
    try:
        root = ET.fromstring(raw)
    except Exception:
        return out
    for it in root.iter('item'):
        title = _text(it.findtext('title'))
        link = (it.findtext('link') or '').strip() or (it.findtext('guid') or '').strip()
        pub = (it.findtext('pubDate') or '').strip()
        desc = _text(it.findtext('description') or '')
        if title:
            out.append({'title': title, 'url': link, 'time': pub, 'summary': desc[:300]})
        if limit and len(out) >= limit:
            return out
    if not out:
        A = '{http://www.w3.org/2005/Atom}'
        for it in root.iter(A + 'entry'):
            title = _text(it.findtext(A + 'title'))
            link = ''
            for l in it.findall(A + 'link'):
                if l.get('rel') in (None, 'alternate') and l.get('href'):
                    link = l.get('href')
                    break
            pub = (it.findtext(A + 'updated') or it.findtext(A + 'published') or '').strip()
            desc = _text(it.findtext(A + 'summary') or it.findtext(A + 'content') or '')
            if title:
                out.append({'title': title, 'url': link, 'time': pub, 'summary': desc[:300]})
            if limit and len(out) >= limit:
                return out
    return out


# ---------------- alphaXiv ----------------
def fetch_alphaxiv(sort='Hot', interval='7 Days', page_size=20):
    url = 'https://api.alphaxiv.org/papers/v3/feed?pageNum=0&pageSize=%d&sort=%s&interval=%s' % (
        page_size, urllib.parse.quote(sort), urllib.parse.quote(interval))
    d = json.loads(_get(url, timeout=20))
    out = []
    for p in d.get('papers', []) or []:
        m = p.get('metrics') or {}
        vis = (m.get('visits_count') or {}).get('last_7_days') or (m.get('visits_count') or {}).get('all') or 0
        sid = p.get('source_id') or ''
        rid = p.get('universal_paper_id') or sid
        url_p = 'https://www.alphaxiv.org/abs/%s' % (rid or p.get('id', ''))
        if re.match(r'^\d{4}\.\d{4,5}', sid or ''):
            url_p = 'https://arxiv.org/abs/%s' % sid
        out.append({
            'title': _text(p.get('title', '')),
            'url': url_p,
            'source': 'alphaXiv·%s' % sort,
            'heat': 'visits %s · votes %s%s' % (vis, m.get('total_votes', 0),
                                                (' · ★%s' % p.get('github_stars')) if p.get('github_stars') else ''),
            'visits': vis, 'votes': m.get('total_votes', 0), 'stars': p.get('github_stars') or 0,
            'date': (p.get('publication_date') or p.get('first_publication_date') or '')[:10],
            'summary': _text(p.get('feed_description') or '')[:200],
            'arxiv_id': sid, 'github': p.get('github_url') or '',
        })
    return out


# ---------------- HuggingFace ----------------
def fetch_hf_daily(limit=100):
    d = json.loads(_get('https://huggingface.co/api/daily_papers?limit=%d' % limit, timeout=25))
    out = []
    for p in d:
        pp = p.get('paper') or {}
        org = (p.get('organization') or (pp.get('organization') or {}))
        orgname = org.get('name', '') if isinstance(org, dict) else str(org or '')
        out.append({
            'id': pp.get('id', ''),
            'title': _text(p.get('title') or pp.get('title') or ''),
            'url': 'https://huggingface.co/papers/%s' % pp.get('id', ''),
            'upvotes': int(pp.get('upvotes') or 0),
            'comments': int(p.get('numComments') or 0),
            'org': orgname,
            'date': (p.get('publishedAt') or pp.get('publishedAt') or '')[:10],
            'summary': _text(p.get('summary') or pp.get('summary') or '')[:220],
        })
    out.sort(key=lambda x: (-x['upvotes'], -x['comments']))
    return out


def fetch_hf_trending(kind='models', limit=15):
    url = 'https://huggingface.co/api/%s?sort=trendingScore&direction=-1&limit=%d' % (kind, limit)
    d = json.loads(_get(url, timeout=20))
    out = []
    for m in d:
        mid = m.get('id') or m.get('modelId') or ''
        out.append({
            'id': mid, 'url': 'https://huggingface.co/%s/%s' % (kind, mid),
            'likes': m.get('likes', 0), 'downloads': m.get('downloads', 0),
            'trending': round(m.get('trendingScore', 0) or 0, 1),
            'created': (m.get('createdAt') or '')[:10],
        })
    return out


# ---------------- arXiv ----------------
def _arxiv_kw_score(text):
    s = 0
    found = []
    for rx, w in KW_RE:
        if rx.search(text):
            s += w
            found.append(rx.pattern)
    return s, found


def fetch_arxiv_cat(cat, keep_new_only=True):
    raw = _get('https://rss.arxiv.org/rss/%s' % cat, timeout=30)
    out = []
    try:
        root = ET.fromstring(raw)
    except Exception:
        return out
    for it in root.iter('item'):
        title = _text(it.findtext('title'))
        link = (it.findtext('link') or '').strip()
        desc = it.findtext('description') or ''
        atype = ''
        m = re.search(r'Announce Type:\s*(\w+)', desc)
        if m:
            atype = m.group(1)
        if keep_new_only and atype and atype != 'new':
            continue
        summ = re.sub(r'^.*?Abstract:\s*', '', desc, flags=re.S)
        summ = re.sub(r'\(https?://[^)]+\)', '', summ)
        summ = _text(summ)
        if not title:
            continue
        out.append({'title': title, 'url': link.split('?')[0], 'cat': cat, 'announce_type': atype,
                    'summary': summ[:600], 'date': (it.findtext('pubDate') or '').strip()})
    return out


# ---------------- GitHub ----------------
def _parse_gh_trending(page, since='daily'):
    out = []
    for a in re.findall(r'<article class="Box-row">(.*?)</article>', page, re.S):
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="/([^"]+)"', a)
        if not m:
            continue
        repo = html.unescape(m.group(1)).strip('/')
        d = re.search(r'<p class="col-9[^"]*">(.*?)</p>', a, re.S)
        s = re.search(r'href="/[^"]+/stargazers"[^>]*>(.*?)</a>', a, re.S)
        f = re.search(r'href="/[^"]+/forks"[^>]*>(.*?)</a>', a, re.S)
        clean = lambda x: re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', x or ''))).strip()
        out.append({
            'repo': repo, 'url': 'https://github.com/%s' % repo,
            'desc': clean(d.group(1))[:120] if d else '',
            'stars': clean(s.group(1)) if s else '', 'forks': clean(f.group(1)) if f else '',
            'since': since, 'source': 'GitHub Trending (%s)' % since,
        })
    return out


def fetch_gh_trending(since='daily', lang=None, spoken=None):
    url = 'https://github.com/trending'
    if lang:
        url += '/' + urllib.parse.quote(lang)
    url += '?since=%s' % since
    if spoken:
        url += '&spoken_language_code=%s' % urllib.parse.quote(spoken)
    return _parse_gh_trending(_get(url, timeout=25).decode('utf-8', 'replace'), since)


def fetch_gh_search(q, sort='stars', per=12, min_stars=0):
    url = 'https://api.github.com/search/repositories?q=%s&sort=%s&order=desc&per_page=%d' % (urllib.parse.quote(q), sort, per)
    d = None
    for attempt in range(4):
        try:
            d = json.loads(_get(url, timeout=25, headers=GH_H))
            break
        except Exception as e:
            if '403' in str(e) and attempt < 3:
                time.sleep(14 * (attempt + 1))   # unauthenticated Search API: 10 req/min (wait for window reset)
                continue
            raise
    if d is None:
        return []
    out = []
    for x in d.get('items', []) or []:
        if (x.get('stargazers_count') or 0) < min_stars:
            continue
        out.append({
            'repo': x['full_name'], 'url': x['html_url'],
            'stars': x.get('stargazers_count', 0), 'forks': x.get('forks_count', 0),
            'created': (x.get('created_at') or '')[:10], 'pushed': (x.get('pushed_at') or '')[:10],
            'desc': _text(x.get('description') or '')[:120],
            'topics': (x.get('topics') or [])[:6], 'lang': x.get('language') or '',
        })
    return out


# ---------------- Hacker News ----------------
def fetch_hn_front(page_size=30):
    d = json.loads(_get('https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=%d' % page_size, timeout=20))
    out = []
    for h in d.get('hits', []):
        out.append({
            'title': h.get('title') or '', 'url': h.get('url') or 'https://news.ycombinator.com/item?id=%s' % h.get('objectID'),
            'hn_url': 'https://news.ycombinator.com/item?id=%s' % h.get('objectID'),
            'points': h.get('points', 0), 'comments': h.get('num_comments', 0),
            'time': h.get('created_at', ''),
        })
    return out


def fetch_hn_ai(days=2, min_points=30, page_size=30):
    # Algolia query is AND-ish across terms (an OR string returns ~0 hits) -> one query per keyword, merge.
    ts = int(time.time()) - days * 86400
    out, seen = [], set()
    for kw in ['AI', 'LLM', 'agent', 'GPT', 'Claude', 'Gemini', 'arXiv', 'robot', 'reasoning']:
        url = ('https://hn.algolia.com/api/v1/search?query=%s&tags=story&numericFilters=created_at_i>%d,points>%d&hitsPerPage=%d'
               % (urllib.parse.quote(kw), ts, min_points, page_size))
        try:
            d = json.loads(_get(url, timeout=20))
        except Exception:
            continue
        for h in d.get('hits', []):
            oid = h.get('objectID')
            if oid in seen or not h.get('title'):
                continue
            seen.add(oid)
            out.append({
                'title': h.get('title') or '', 'url': h.get('url') or 'https://news.ycombinator.com/item?id=%s' % oid,
                'hn_url': 'https://news.ycombinator.com/item?id=%s' % oid,
                'points': h.get('points', 0), 'comments': h.get('num_comments', 0), 'time': h.get('created_at', ''),
                'kw': kw,
            })
    out.sort(key=lambda x: -(x.get('points') or 0))
    return out


def fetch_blog(name, url, limit=12):
    raw = _get(url, timeout=20)
    its = _parse_rss(raw, limit=limit)
    for it in its:
        it['source'] = name
    return its


def fetch_anthropic_gnews(when='2d', limit=15):
    q = urllib.parse.quote('site:anthropic.com when:%s' % when)
    raw = _get('https://news.google.com/rss/search?q=%s&hl=en-US&gl=US&ceid=US:en' % q, timeout=20)
    its = _parse_rss(raw, limit=limit)
    for it in its:
        it['source'] = 'Anthropic (Google News)'
    return its


def fetch_all(workers=24):
    t0 = time.time()
    res = {'errors': {}}
    # --- parallel jobs ---
    jobs = {}
    with cf.ThreadPoolExecutor(workers) as ex:
        jobs['ax_hot'] = ex.submit(fetch_alphaxiv, 'Hot', '7 Days', 20)
        jobs['ax_github'] = ex.submit(fetch_alphaxiv, 'GitHub', '7 Days', 15)
        jobs['ax_likes'] = ex.submit(fetch_alphaxiv, 'Likes', '7 Days', 15)
        jobs['ax_views'] = ex.submit(fetch_alphaxiv, 'Views', '7 Days', 15)
        jobs['hf_daily'] = ex.submit(fetch_hf_daily, 100)
        jobs['hf_models'] = ex.submit(fetch_hf_trending, 'models', 15)
        jobs['hf_datasets'] = ex.submit(fetch_hf_trending, 'datasets', 15)
        jobs['hf_spaces'] = ex.submit(fetch_hf_trending, 'spaces', 15)
        jobs['gh_daily'] = ex.submit(fetch_gh_trending, 'daily')
        jobs['gh_weekly'] = ex.submit(fetch_gh_trending, 'weekly')
        # GitHub Search API is 10 req/min unauthenticated: run the 3 searches sequentially (not in the pool)
        jobs_keys_excluded = set()
        jobs['hn_front'] = ex.submit(fetch_hn_front, 30)
        jobs['hn_ai'] = ex.submit(fetch_hn_ai, 2, 30, 30)
        jobs['anthropic'] = ex.submit(fetch_anthropic_gnews, '2d', 15)
        for i, cat in enumerate(ARXIV_CATS):
            jobs['arxiv_' + cat] = ex.submit(fetch_arxiv_cat, cat)
        for name, url in LAB_BLOGS:
            jobs['blog_' + name] = ex.submit(fetch_blog, name, url, 12)
        out = {}
        for k, f in jobs.items():
            try:
                out[k] = f.result()
            except Exception as e:
                res['errors'][k] = '%s: %s' % (type(e).__name__, str(e)[:100])
                out[k] = None
        d7 = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
        d30 = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
        for k, q in (('gh_fresh_llm', 'topic:llm created:>%s' % d7),
                     ('gh_fresh_ai', 'topic:ai created:>%s' % d7),
                     ('gh_hot30', 'topic:llm created:>%s' % d30)):
            try:
                out[k] = f.result() if False else None
            except Exception:
                pass
        # (sequential to respect 10/min search quota; each has its own retry)
        for k, q in (('gh_fresh_llm', 'topic:llm created:>%s' % d7),
                     ('gh_fresh_ai', 'topic:ai created:>%s' % d7),
                     ('gh_hot30', 'topic:llm created:>%s' % d30)):
            try:
                out[k] = fetch_gh_search(q, 'stars', 15, 200 if k == 'gh_hot30' else 0)
            except Exception as e:
                res['errors'][k] = '%s: %s' % (type(e).__name__, str(e)[:80])
                out[k] = []
            time.sleep(3.0)
    # --- assemble ---
    # 1) hottest papers: merge alphaXiv sorts by arxiv id, keep max visits/votes
    hot = {}
    for k in ('ax_hot', 'ax_github', 'ax_likes', 'ax_views'):
        for p in (out.get(k) or []):
            key = p.get('arxiv_id') or p['title'].lower()[:60]
            if key not in hot:
                hot[key] = dict(p)
            else:
                hot[key]['visits'] = max(hot[key]['visits'], p['visits'])
                hot[key]['votes'] = max(hot[key]['votes'], p['votes'])
                hot[key]['stars'] = max(hot[key]['stars'], p['stars'])
                if p['source'] not in hot[key]['source']:
                    hot[key]['source'] += ' + ' + p['source'].split('·')[-1]
    ax = sorted(hot.values(), key=lambda x: -(x['visits'] + x['votes'] * 10))
    hf = out.get('hf_daily') or []
    res['alphaxiv_hot'] = ax[:30]
    res['hf_daily_top'] = hf[:25]
    # 2) arXiv pick: per category top by keyword score (new only), plus global dedupe
    by_cat, seen, picked = {}, set(), []
    for cat in ARXIV_CATS:
        arr = out.get('arxiv_' + cat) or []
        by_cat[cat] = len(arr)
        scored = []
        for it in arr:
            s, _ = _arxiv_kw_score(it['title'] + ' ' + it['summary'])
            scored.append((s, it))
        scored.sort(key=lambda x: -x[0])
        top = [it for s, it in scored[:25] if s > 0][:12] or [it for s, it in scored[:5]]
        for it in top:
            if it['url'] in seen:
                continue
            seen.add(it['url'])
            it['kw_score'] = next((s for s, i2 in scored if i2 is it), 0)
            picked.append(it)
    picked.sort(key=lambda x: -x['kw_score'])
    res['arxiv_by_category_counts'] = by_cat
    res['arxiv_picked'] = picked[:50]
    # 3) GitHub
    seen_r = set()
    def uniq(repos):
        o = []
        for r in repos or []:
            if not r or r['repo'] in seen_r:
                continue
            seen_r.add(r['repo'])
            o.append(r)
        return o
    gd = uniq(out.get('gh_daily'))
    gw = uniq(out.get('gh_weekly'))
    fresh = uniq((out.get('gh_fresh_llm') or []) + (out.get('gh_fresh_ai') or []))
    fresh.sort(key=lambda x: -(x.get('stars') or 0))
    hot30 = out.get('gh_hot30') or []
    res['github'] = {'trending_daily': gd, 'trending_weekly': gw, 'fresh_7d': fresh, 'hot_30d': uniq(hot30)}
    res['models'] = {'trending': out.get('hf_models') or [], 'datasets': out.get('hf_datasets') or [], 'spaces': out.get('hf_spaces') or []}
    res['hn'] = {'front_page': out.get('hn_front') or [], 'ai_search': out.get('hn_ai') or []}
    blogs = []
    for name, url in LAB_BLOGS:
        for it in (out.get('blog_' + name) or []):
            blogs.append(it)
    blogs += (out.get('anthropic') or [])
    res['blogs'] = blogs
    res['stats'] = {
        'alphaxiv_hot': len(res['alphaxiv_hot']), 'hf_daily': len(res['hf_daily_top']),
        'arxiv_cats': len(ARXIV_CATS), 'arxiv_picked': len(res['arxiv_picked']),
        'github_trending_daily': len(gd), 'github_trending_weekly': len(gw), 'github_fresh_7d': len(fresh), 'github_hot_30d': len(res['github']['hot_30d']),
        'hf_models': len(res['models']['trending']), 'hn_front': len(res['hn']['front_page']), 'hn_ai': len(res['hn']['ai_search']),
        'blogs': len(blogs), 'elapsed_sec': round(time.time() - t0, 1),
    }
    return res


def render_ai(a, top_papers=12, top_arxiv=15, top_fresh=10, top_blog=12):
    L = []
    st = a.get('stats', {})
    L.append('## 🤖 AI 研究雷达（paper / GitHub / 模型 / 实验室）')
    L.append('')
    L.append('> alphaXiv 热榜(7天) + HF Daily Papers(%d 篇按赞) + arXiv %d 类 RSS(仅 new，关键词加权) + GitHub 日/周趋势/7 天新仓库/30 天新星 + HF 趋势模型/数据集/Space + HN 首页/AI 搜索 + %d 个实验室博客 RSS（Anthropic 走 Google News）。' % (
        st.get('hf_daily', 0), st.get('arxiv_cats', 0), st.get('blogs', 0)))
    L.append('')
    # hottest papers (alphaXiv)
    ax = a.get('alphaxiv_hot') or []
    if ax:
        L.append('### 📈 alphaXiv 最热论文（7 天，按 visits+votes 综合）')
        for p in ax[:top_papers]:
            L.append('- [%s](%s) — %s · %s' % (p['title'][:110], p.get('url', ''), p.get('heat', ''), p.get('date', '')))
        L.append('')
    # HF daily
    hf = a.get('hf_daily_top') or []
    if hf:
        L.append('### 🤗 HuggingFace Daily Papers 高赞（按 upvotes 排序）')
        for p in hf[:top_papers]:
            org = (' · ' + p['org']) if p.get('org') else ''
            L.append('- [%s](%s) — ▲%d · 💬%d%s' % (p['title'][:110], p.get('url', ''), p.get('upvotes', 0), p.get('comments', 0), org))
        L.append('')
    # arXiv picked
    ar = a.get('arxiv_picked') or []
    if ar:
        L.append('### 📄 arXiv 今日 new（11 类 RSS，关键词加权前 %d）' % top_arxiv)
        for p in ar[:top_arxiv]:
            L.append('- [%s](%s) — %s · kw=%s' % (p['title'][:110], p.get('url', ''), p.get('cat', ''), p.get('kw_score', '')))
        L.append('')
    # GitHub
    g = a.get('github') or {}
    if g.get('trending_daily') or g.get('fresh_7d'):
        L.append('### 🐙 GitHub 热点')
        if g.get('fresh_7d'):
            L.append('**近 7 天新建 AI/LLM 仓库（stars）**')
            for r in g['fresh_7d'][:top_fresh]:
                L.append('- [%s](%s) ★%s · 建于 %s — %s' % (r['repo'], r['url'], r.get('stars', ''), r.get('created', ''), r.get('desc', '')[:80]))
        if g.get('trending_weekly'):
            L.append('')
            L.append('**GitHub Trending 周榜（前 10）**')
            for r in g['trending_weekly'][:10]:
                L.append('- [%s](%s) ★%s — %s' % (r['repo'], r['url'], r.get('stars', ''), r.get('desc', '')[:80]))
        if g.get('hot_30d'):
            L.append('')
            L.append('**近 30 天新建、stars 最高的 AI 仓库**')
            for r in g['hot_30d'][:8]:
                L.append('- [%s](%s) ★%s · 建于 %s — %s' % (r['repo'], r['url'], r.get('stars', ''), r.get('created', ''), r.get('desc', '')[:80]))
        L.append('')
    # HF trending models/datasets/spaces
    m = a.get('models') or {}
    if m.get('trending'):
        L.append('### 🔥 HF 趋势模型（trendingScore）')
        for x in m['trending'][:10]:
            L.append('- [%s](%s) — likes %s · downloads %s · 新建 %s' % (x['id'], x['url'], x.get('likes', 0), x.get('downloads', 0), x.get('created', '')))
        L.append('')
    if m.get('datasets'):
        L.append('### 🗂 HF 趋势数据集 / Space')
        for x in m['datasets'][:6]:
            L.append('- [%s](%s) — likes %s' % (x['id'], x['url'], x.get('likes', 0)))
        for x in (m.get('spaces') or [])[:4]:
            L.append('- [%s](%s) — likes %s' % (x['id'], x['url'], x.get('likes', 0)))
        L.append('')
    # HN
    hn = a.get('hn') or {}
    if hn.get('front_page'):
        L.append('### 🟠 Hacker News 首页 + AI 热帖')
        seen_t = set()
        for h in (hn.get('front_page') or [])[:12]:
            if h['title'] in seen_t:
                continue
            seen_t.add(h['title'])
            L.append('- [%s](%s) — %s 分 · %s 评论%s' % (h['title'][:100], h.get('url', ''), h.get('points', 0), h.get('comments', 0),
                                                     (' · [讨论](%s)' % h.get('hn_url')) if h.get('hn_url') else ''))
        for h in (hn.get('ai_search') or []):
            if len(seen_t) >= 24 or h['title'] in seen_t:
                continue
            seen_t.add(h['title'])
            L.append('- [%s](%s) — %s 分 · AI 搜索' % (h['title'][:100], h.get('url', ''), h.get('points', 0)))
        L.append('')
    # blogs: round-robin across sources (OpenAI posts 10+/day and would otherwise fill the section), max 2 per source
    bl = a.get('blogs') or []
    if bl:
        by_src = collections.OrderedDict()
        for b in bl:
            by_src.setdefault(b.get('source', '?'), []).append(b)
        # sort each source's items newest first when a parsable date exists
        def _ts(x):
            t = x.get('time') or ''
            try:
                from email.utils import parsedate_to_datetime
                return parsedate_to_datetime(t).timestamp()
            except Exception:
                return 0
        for k in by_src:
            by_src[k] = sorted(by_src[k], key=lambda x: -_ts(x))[:2]
        L.append('### 🏛 实验室/行业博客 & Newsletter（每源最多 2 条新帖，交替排列）')
        keys = list(by_src.keys())
        for i in range(2):
            for k in keys:
                if i < len(by_src[k]):
                    b = by_src[k][i]
                    if len([1 for line in L if line.startswith('- [') and (' · ' + k) in line]) >= 24:
                        break
                    L.append('- [%s](%s) — %s%s' % (b['title'][:100], b.get('url', ''), k, (' · ' + b['time'][:16]) if b.get('time') else ''))
        L.append('')
    return '\n'.join(L) + '\n'


if __name__ == '__main__':
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    a = fetch_all()
    print(json.dumps(a['stats'], ensure_ascii=False))
    print('errors:', a.get('errors'))
    md = render_ai(a)
    print(md[:1500])
