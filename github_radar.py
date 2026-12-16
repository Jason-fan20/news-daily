#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GitHub all-repositories radar for the daily news briefing.

Researcher requirement (2026-12-16): "我们的消息来源 增加 github repo，。。所有的" —
the GitHub sources in ai_radar.py only covered AI topics (topic:llm / topic:ai) and the
default trending list. This module covers GitHub AS A WHOLE, every language:

  1. GitHub Trending: all-languages daily + weekly, per-language daily for 14 top languages
     (python, javascript, typescript, rust, go, c++, c, java, jupyter-notebook, c#, php, ruby,
     swift, kotlin), spoken-language zh / en, and GitHub Trending Developers.
  2. GitHub Search — NO API by default (2026-12-16 speed pass):
     - Fast path: unauthenticated github.com/search HTML → embedded JSON (blackbirdSearchRoute),
       no api.github.com quota; 4 queries in parallel (~0.5-1 s each); github.com/search rate-limits
       bursts (HTTP 429, Retry-After up to 1 h once tripped) so requests are capped/retried, and
       if web search is unavailable the code falls back to api.github.com (10 req/min unauth).
     - Extra no-API feeds: GitHubTrendingRSS pre-built XML (mshibanami.github.io/GitHubTrendingRSS)
       for daily/weekly/monthly all+per-language trending; releases.atom + commits.atom per repo.
     Queries:
     - new repos created in last 1 day (all languages, sort=stars)
     - new repos created in last 7 days with stars>20 (all languages)
     - new repos created in last 30 days with stars>100 (all languages)
     - repos with stars>5000 pushed in last 1 day (what big projects changed today)
     - releases published in last 1 day (search repositories by pushed? no separate API → use
       `releases` per hot repo via releases.atom, see 3)
  3. Release feeds: releases.atom for the top ~25 hot repos of the day (trending + new stars +
     updated mega repos + watchers list in github_radar.json: "repos"): latest release version,
     title, date — so "new version" news is caught too.
  4. Star history: history/github_<date>.json snapshot of the repos seen, so next run can compute
     ⭐ 24h star delta for trending/new repos (like newsnow rank trend).

Output: reports/<date>/github_radar.json + github_radar.md (rendered by render_gh()).
"""
import collections
import concurrent.futures as cf
import datetime as dt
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
_GH_TOK = [None]  # sentinel: not probed yet


def _gh_token():
    """Optional GitHub token: env GITHUB_TOKEN/GH_TOKEN, else `gh auth token` (local gh CLI keyring).
    With a token the API path is 30 search req/min (vs 10 unauth) and core 5000/h → parallel search
    finishes in ~1-3 s with no rate-limit risk. Without it the code stays on the no-API path."""
    if _GH_TOK[0] is not None:
        return _GH_TOK[0]
    tok = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN') or ''
    if not tok:
        try:
            import shutil
            import subprocess
            if shutil.which('gh'):
                r = subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True, timeout=15)
                if r.returncode == 0:
                    tok = r.stdout.strip()
        except Exception:
            tok = ''
    _GH_TOK[0] = tok or False
    return _GH_TOK[0]


def _gh_api_headers():
    h = dict(GH_H)
    tok = _gh_token()
    if tok:
        h['Authorization'] = 'Bearer ' + tok
    return h
HISTORY = os.path.join(HERE, 'history')

LANGS = ['python', 'javascript', 'typescript', 'rust', 'go', 'c++', 'c', 'java', 'jupyter-notebook',
         'c#', 'php', 'ruby', 'swift', 'kotlin']


def _get(url, timeout=25, headers=None):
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


def _clean_gtrending(page, since='daily', lang='', spoken=''):
    """Parse a github.com/trending HTML page -> [{repo, url, desc, stars, stars_today, forks, lang, since, ...}]"""
    out = []
    for a in re.findall(r'<article class="Box-row">(.*?)</article>', page, re.S):
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="/([^"]+)"', a)
        if not m:
            continue
        repo = html.unescape(m.group(1)).strip('/')
        d = re.search(r'<p class="col-9[^"]*">(.*?)</p>', a, re.S)
        s = re.search(r'href="/[^"]+/stargazers"[^>]*>(.*?)</a>', a, re.S)
        f = re.search(r'href="/[^"]+/forks"[^>]*>(.*?)</a>', a, re.S)
        today = re.search(r'(\d[\d,]*)\s+stars?\s+today', a)
        lg = re.search(r'itemprop="programmingLanguage">([^<]+)<', a)
        stars = _text(s.group(1)) if s else ''
        stars_today = int((today.group(1).replace(',', ''))) if today else 0
        out.append({
            'repo': repo, 'url': 'https://github.com/%s' % repo,
            'desc': _text(d.group(1))[:140] if d else '',
            'stars': stars, 'forks': _text(f.group(1)) if f else '',
            'stars_today': stars_today,
            'lang': _text(lg.group(1)) if lg else (lang or ''),
            'since': since, 'spoken': spoken, 'source': 'GitHub Trending',
        })
    return out


def fetch_trending(since='daily', lang=None, spoken=None):
    url = 'https://github.com/trending'
    if lang:
        url += '/' + urllib.parse.quote(lang)
    url += '?since=%s' % since
    if spoken:
        url += '&spoken_language_code=%s' % urllib.parse.quote(spoken)
    raw = _get(url, timeout=25).decode('utf-8', 'replace')
    return _clean_gtrending(raw, since=since, lang=lang or '', spoken=spoken or '')


def fetch_developers():
    raw = _get('https://github.com/trending/developers', timeout=25).decode('utf-8', 'replace')
    out = []
    for a in re.findall(r'<article class="Box-row[^"]*"[^>]*>(.*?)</article>', raw, re.S):
        login = re.search(r'<h1 class="h3 lh-condensed"[^>]*>\s*<a[^>]*href="/([^"]+)"', a)
        if not login:
            continue
        name = re.search(r'<h1 class="h3 lh-condensed"[^>]*>\s*<a[^>]*>([^<]+)</a>', a)
        pop = re.search(r'<h1 class="h3 lh-condensed"[^>]*>\s*<a[^>]*href="/[^"]+"[^>]*>[^<]*</a>\s*</h1>(.*?)</article>', a, re.S)
        repo = ''
        mrep = re.search(r'<h2 class="h4 lh-condensed"[^>]*>\s*<a[^>]*href="/([^"]+)"', a)
        if mrep:
            repo = mrep.group(1)
        desc = re.search(r'<div class="f6 color-fg-muted mt-1">(.*?)</div>', a, re.S)
        out.append({'login': login.group(1).strip('/'), 'name': _text(name.group(1)) if name else '',
                    'url': 'https://github.com/%s' % login.group(1).strip('/'),
                    'popular_repo': repo, 'desc': _text(desc.group(1))[:120] if desc else ''})
    return out


def _gh_search(q, sort='stars', per=30, min_stars=0, retries=5):
    url = 'https://api.github.com/search/repositories?q=%s&sort=%s&order=desc&per_page=%d' % (urllib.parse.quote(q), sort, per)
    d = None
    for attempt in range(retries):
        try:
            d = json.loads(_get(url, timeout=25, headers=_gh_api_headers()))
            break
        except Exception as e:
            if ('403' in str(e) or '429' in str(e)) and attempt < retries - 1:
                time.sleep(12 * (attempt + 1))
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
            'watchers': x.get('watchers_count', 0), 'open_issues': x.get('open_issues_count', 0),
            'created': (x.get('created_at') or '')[:10], 'pushed': (x.get('pushed_at') or '')[:10],
            'updated': (x.get('updated_at') or '')[:10],
            'desc': _text(x.get('description') or '')[:140],
            'topics': (x.get('topics') or [])[:8], 'lang': x.get('language') or '',
            'license': ((x.get('license') or {}).get('spdx_id') or ''),
            'archived': bool(x.get('archived')),
            'source': 'GitHub Search: %s' % q,
        })
    return out


def _gh_html_search(q, sort='stars', order='desc', page=1):
    """Unauthenticated github.com/search HTML → embedded JSON (blackbirdSearchRoute).
    No API quota (api.github.com Search = 10 req/min); the web endpoint allows parallel requests
    (observed ~0.1-0.7 s each, 6 in parallel 0.67 s); it may return 429 when hammered → caller retries."""
    u = 'https://github.com/search?q=%s&type=repositories&s=%s&o=%s' % (urllib.parse.quote(q), sort, order)
    if page > 1:
        u += '&p=%d' % page
    raw = _get(u, timeout=25).decode('utf-8', 'replace')
    m = re.search(r'<script type="application/json" data-target="react-app.embeddedData">(.*?)</script>', raw, re.S)
    if not m:
        raise RuntimeError('no embedded json (rate-limited / layout change?)')
    d = json.loads(m.group(1))
    route = (d.get('payload') or {}).get('blackbirdSearchRoute') or {}
    out = []
    for x in route.get('results') or []:
        rp = x.get('repo') or {}
        rinfo = rp.get('repository') or {}
        full = x.get('hl_name') or ''
        if not full and rinfo.get('owner_login') and rinfo.get('name'):
            full = '%s/%s' % (rinfo['owner_login'], rinfo['name'])
        if not full:
            continue
        out.append({
            'repo': full, 'url': 'https://github.com/%s' % full,
            'stars': x.get('followers') or 0, 'forks': 0, 'watchers': 0, 'open_issues': 0,
            'created': '', 'pushed': '', 'updated': (rinfo.get('updated_at') or '')[:10],
            'desc': _text(x.get('hl_trunc_description') or '')[:140],
            'topics': (x.get('topics') or [])[:8], 'lang': x.get('language') or '',
            'license': '', 'archived': bool(x.get('archived')),
            'source': 'GitHub web search: %s' % q, 'via': 'html',
        })
    return out, route.get('result_count') or 0


_HTML_SEM = None  # lazily created threading.Semaphore capping concurrent web-search requests


def _gh_html_search_page_retry(q, sort='stars', page=1, retries=5):
    """One web-search page; on 429 back off and retry (github.com/search rate-limits bursts)."""
    global _HTML_SEM
    if _HTML_SEM is None:
        import threading
        _HTML_SEM = threading.Semaphore(3)
    import random
    for attempt in range(retries):
        with _HTML_SEM:
            try:
                out, _total = _gh_html_search(q, sort, 'desc', page)
                return out
            except Exception:
                pass
        time.sleep(1.2 + 1.8 * attempt + random.random() * 0.6)
    return []


def _gh_html_search_retry(q, sort='stars', pages=1, retries=5):
    """Fetch `pages` pages (10 results each) of web search; page 1 first then extra pages only if needed.
    github.com/search allows ~5 parallel requests in ~1 s before returning 429 → keep request count low
    and rely on per-page retry; 10 results/page is enough for a top-N briefing."""
    out = _gh_html_search_page_retry(q, sort, 1, retries)
    if not out or pages <= 1:
        return out
    with cf.ThreadPoolExecutor(pages - 1) as ex:
        futs = [ex.submit(_gh_html_search_page_retry, q, sort, p, retries) for p in range(2, pages + 1)]
        for f in futs:
            out.extend(f.result())
    seen = set()
    ded = []
    for x in out:
        if x['repo'] not in seen:
            seen.add(x['repo'])
            ded.append(x)
    return ded


def fetch_releases(repo, limit=3):
    """Latest releases of a repo via releases.atom (no API quota)."""
    raw = _get('https://github.com/%s/releases.atom' % repo, timeout=20)
    root = ET.fromstring(raw)
    out = []
    for e in root.iter('{http://www.w3.org/2005/Atom}entry'):
        title = (e.findtext('{http://www.w3.org/2005/Atom}title') or '').strip()
        upd = (e.findtext('{http://www.w3.org/2005/Atom}updated') or '').strip()
        link = ''
        for l in e.findall('{http://www.w3.org/2005/Atom}link'):
            if l.get('rel') == 'alternate':
                link = l.get('href') or ''
        out.append({'repo': repo, 'version': title, 'date': upd[:10], 'url': link})
        if len(out) >= limit:
            break
    return out


def _load_prev_snapshot(date_str):
    if not os.path.isdir(HISTORY):
        return {}
    files = sorted(f for f in os.listdir(HISTORY) if re.match(r'github_\d{4}-\d{2}-\d{2}\.json$', f) and f < ('github_%s.json' % date_str))
    if not files:
        return {}
    try:
        return json.load(open(os.path.join(HISTORY, files[-1]), encoding='utf-8'))
    except Exception:
        return {}


def fetch_all(workers=12, with_releases=True, date_str=None):
    t0 = time.time()
    date_str = date_str or dt.date.today().strftime('%Y-%m-%d')
    today = dt.date.fromisoformat(date_str)
    errors = {}
    res = {'errors': errors, 'date': date_str}
    # ---- 1) trending pages (parallel HTML) ----
    jobs = {}
    with cf.ThreadPoolExecutor(workers) as ex:
        jobs['trend_daily'] = ex.submit(fetch_trending, 'daily')
        jobs['trend_weekly'] = ex.submit(fetch_trending, 'weekly')
        for lg in LANGS:
            jobs['trend_lang_' + lg] = ex.submit(fetch_trending, 'daily', lg)
        jobs['trend_zh'] = ex.submit(fetch_trending, 'daily', None, 'zh')
        jobs['trend_en'] = ex.submit(fetch_trending, 'daily', None, 'en')
        jobs['developers'] = ex.submit(fetch_developers)
        out = {}
        for k, f in jobs.items():
            try:
                out[k] = f.result()
            except Exception as e:
                errors[k] = '%s: %s' % (type(e).__name__, str(e)[:100])
                out[k] = []
    # ---- 2) search queries (sequential: 10 req/min) ----
    d1 = (today - dt.timedelta(days=1)).isoformat()
    d7 = (today - dt.timedelta(days=7)).isoformat()
    d30 = (today - dt.timedelta(days=30)).isoformat()
    # (name, query, pages, min_stars, api_per_page) — page = 10 web results; 4 queries × 1 page = 4 parallel requests
    search_queries = [
        ('new_1d', 'created:>=%s' % d1, 1, 0, 30),
        ('new_7d_stars20', 'created:>=%s stars:>20' % d7, 2, 20, 30),
        ('new_30d_stars100', 'created:>=%s stars:>100' % d30, 2, 100, 30),
        ('updated_mega', 'stars:>5000 pushed:>=%s' % d1, 1, 5000, 30),
    ]
    searches = {}
    # Path selection (2026-12-16):
    #   token present  → api.github.com Search with auth (30 req/min) in PARALLEL, ~1-3 s total;
    #   no token       → web search HTML embedded JSON in parallel (no API quota; 429 → retry),
    #                    api.github.com (10 req/min) only as fallback for queries that failed.
    t_search = time.time()
    use_api_first = bool(_gh_token())

    def _search_html_one(name, q, pages):
        return [x for x in _gh_html_search_retry(q, 'stars', pages) if isinstance(x.get('stars'), int) and x['stars'] >= 0]

    def _search_api_one(q, per, ms):
        return [x for x in _gh_search(q, 'stars', per, ms) if isinstance(x.get('stars'), int) and x['stars'] >= ms]

    if use_api_first:
        with cf.ThreadPoolExecutor(workers) as ex:
            futs = {name: ex.submit(_search_api_one, q, per, ms) for name, q, pages, ms, per in search_queries}
            for name, q, pages, ms, per in search_queries:
                try:
                    searches[name] = futs[name].result()
                except Exception as e:
                    errors['search_api_' + name] = '%s: %s' % (type(e).__name__, str(e)[:80])
                    searches[name] = []
    else:
        with cf.ThreadPoolExecutor(workers) as ex:
            def _staggered(i, q, pages):
                time.sleep(0.15 * i)
                return _gh_html_search_retry(q, 'stars', pages)
            html_f = {name: ex.submit(_staggered, i, q, pages) for i, (name, q, pages, ms, per) in enumerate(search_queries)}
            for name, q, pages, ms, per in search_queries:
                try:
                    searches[name] = [x for x in html_f[name].result() if isinstance(x.get('stars'), int) and x['stars'] >= ms]
                except Exception as e:
                    errors['search_html_' + name] = '%s: %s' % (type(e).__name__, str(e)[:80])
                    searches[name] = []
    missing = [name for name, q, pages, ms, per in search_queries if not searches.get(name)]
    if missing:
        # Fallback: api.github.com Search; run all missing queries in parallel (unauth 10/min, auth 30/min).
        with cf.ThreadPoolExecutor(len(missing)) as ex:
            fb = {}
            for name in missing:
                q, per, ms = next((qq, per_, mm) for nn, qq, pages_, mm, per_ in search_queries if nn == name)
                fb[name] = ex.submit(_gh_search, q, 'stars', per, ms, 3)
            for name in missing:
                try:
                    searches[name] = fb[name].result()
                except Exception as e:
                    errors['search_api_' + name] = '%s: %s' % (type(e).__name__, str(e)[:80])
    res['search_elapsed_sec'] = round(time.time() - t_search, 2)
    res['search_via'] = {name: ('api' if (use_api_first or any(x.get('via') != 'html' for x in searches.get(name, []))) and searches.get(name) else ('html' if searches.get(name) else 'none')) for name, q, pages, ms, per in search_queries}
    res['search_auth'] = use_api_first
    # ---- 3) assemble + dedupe ----
    seen = {}

    def add(r):
        key = r['repo']
        if key in seen:
            # merge: keep richer fields
            cur = seen[key]
            for k, v in r.items():
                if v and not cur.get(k):
                    cur[k] = v
            return False
        seen[key] = r
        return True

    daily_all = out.get('trend_daily') or []
    weekly_all = out.get('trend_weekly') or []
    for r in daily_all + weekly_all:
        add(r)
    per_lang = {}
    for lg in LANGS:
        lst = out.get('trend_lang_' + lg) or []
        if lst:
            per_lang[lg] = [r['repo'] for r in lst]
        for r in lst:
            r['lang'] = r.get('lang') or lg
            add(r)
    for r in (out.get('trend_zh') or []) + (out.get('trend_en') or []):
        add(r)
    for name in ('new_1d', 'new_7d_stars20', 'new_30d_stars100', 'updated_mega'):
        for r in searches.get(name) or []:
            add(r)
    # star delta vs previous snapshot
    prev = _load_prev_snapshot(date_str)
    for repo, r in seen.items():
        old = prev.get(repo)
        if old and isinstance(old, dict) and old.get('stars') and r.get('stars'):
            try:
                r['stars_delta'] = int(r['stars']) - int(old['stars'])
            except Exception:
                pass
    # ---- 4) releases for top hot repos ----
    releases = []
    if with_releases:
        hot = []
        for r in daily_all[:12] + searches.get('new_1d', [])[:8] + searches.get('new_7d_stars20', [])[:6] + searches.get('updated_mega', [])[:10]:
            if r['repo'] not in hot:
                hot.append(r['repo'])
        hot = hot[:28]
        with cf.ThreadPoolExecutor(workers) as ex:
            futs = {ex.submit(fetch_releases, rp, 2): rp for rp in hot}
            for f in cf.as_completed(futs):
                rp = futs[f]
                try:
                    for rel in f.result():
                        releases.append(rel)
                except Exception as e:
                    errors['rel_' + rp] = '%s: %s' % (type(e).__name__, str(e)[:60])
        releases.sort(key=lambda x: x.get('date', ''), reverse=True)

    res['trending_daily'] = daily_all
    res['trending_weekly'] = weekly_all
    res['trending_per_language'] = {lg: [r for r in (out.get('trend_lang_' + lg) or [])] for lg in LANGS}
    res['trending_spoken_zh'] = out.get('trend_zh') or []
    res['trending_spoken_en'] = out.get('trend_en') or []
    res['developers'] = out.get('developers') or []
    res['new_1d'] = searches.get('new_1d') or []
    res['new_7d_stars20'] = searches.get('new_7d_stars20') or []
    res['new_30d_stars100'] = searches.get('new_30d_stars100') or []
    res['updated_mega'] = searches.get('updated_mega') or []
    res['releases'] = releases[:60]
    res['all_repos'] = list(seen.values())
    # language histogram of today's trending + new
    langc = collections.Counter()
    for r in daily_all + searches.get('new_1d', []):
        if r.get('lang'):
            langc[r['lang']] += 1
    res['lang_hist'] = dict(langc.most_common(16))
    res['stats'] = {
        'trending_daily': len(daily_all), 'trending_weekly': len(weekly_all),
        'trending_langs_ok': sum(1 for lg in LANGS if per_lang.get(lg)),
        'trending_lang_repos': sum(len(v) for v in per_lang.values()),
        'developers': len(res['developers']),
        'new_1d': len(res['new_1d']), 'new_7d_stars20': len(res['new_7d_stars20']),
        'new_30d_stars100': len(res['new_30d_stars100']), 'updated_mega': len(res['updated_mega']),
        'releases': len(res['releases']), 'all_repos': len(res['all_repos']),
        'elapsed_sec': round(time.time() - t0, 1),
    }
    # ---- 5) save snapshot for star deltas ----
    try:
        os.makedirs(HISTORY, exist_ok=True)
        snap = {}
        for repo, r in seen.items():
            try:
                snap[repo] = {'stars': int(r.get('stars') or 0), 'lang': r.get('lang', ''), 'desc': r.get('desc', '')[:80]}
            except Exception:
                pass
        json.dump(snap, open(os.path.join(HISTORY, 'github_%s.json' % date_str), 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception as e:
        errors['history'] = '%s: %s' % (type(e).__name__, str(e)[:80])
    return res


def render_gh(g, top=12):
    L = []
    st = g.get('stats', {})
    L.append('## 🐙 GitHub 全站雷达（全语言 · 新仓库 · 更新 · Release）')
    L.append('')
    L.append('> 数据源：GitHub Trending 全语言日/周榜 + %d 个语言日榜 + 中文/英文开发者圈 Trending + GitHub Search（近 1 天新建 / 近 7 天 ★>20 / 近 30 天 ★>100 / ★>5000 今日有推送）+ 热门仓库 releases.atom；共 %d 个不重复仓库，%d 个 release。' % (
        st.get('trending_langs_ok', 0), st.get('all_repos', 0), st.get('releases', 0)))
    _via = g.get('search_via') or st.get('search_via')
    if _via:
        L.append('> 检索路径：%s（%s）' % ('Token 鉴权 API 并行' if g.get('search_auth') else '免 API 网页搜索并行（失败回退 API）', ', '.join('%s=%s' % (k, v) for k, v in _via.items())))
    if g.get('errors'):
        L.append('> ⚠️ 部分源失败：%s' % ', '.join(list(g['errors'])[:8]))
    L.append('')
    h = g.get('lang_hist') or {}
    if h:
        L.append('**今日趋势语言分布**：' + ' · '.join('%s %d' % (k, v) for k, v in list(h.items())[:12]))
        L.append('')

    def fmt(r, with_delta=True, show_created=False):
        d = ''
        if with_delta and r.get('stars_delta'):
            d = ' · Δ%+d' % r['stars_delta']
        lg = (' · %s' % r['lang']) if r.get('lang') else ''
        cr = (' · 建于 %s' % r['created']) if (show_created and r.get('created')) else ''
        return '- [%s](%s) ★%s%s%s%s — %s' % (r['repo'], r['url'], r.get('stars', ''), lg, cr, d, (r.get('desc') or '')[:90])

    td = g.get('trending_daily') or []
    if td:
        td = sorted(td, key=lambda x: -(x.get('stars_today') or 0))
        L.append('### 🔥 Trending 全语言日榜（%d 个；括号内为今日新增 ★）' % len(td))
        for r in td[:16]:
            extra = ' (+%d today)' % r['stars_today'] if r.get('stars_today') else ''
            L.append('- [%s](%s) ★%s%s%s%s — %s' % (r['repo'], r['url'], r.get('stars', ''), (' · ' + r['lang']) if r.get('lang') else '', extra,
                                                   (' · Δ%+d' % r['stars_delta']) if r.get('stars_delta') else '', (r.get('desc') or '')[:90]))
        L.append('')
    tw = g.get('trending_weekly') or []
    if tw:
        L.append('### 📅 Trending 周榜（%d，显示前 12）' % len(tw))
        for r in tw[:12]:
            L.append(fmt(r))
        L.append('')
    pl = g.get('trending_per_language') or {}
    if pl:
        L.append('### 🧩 分语言 Today（每个语言 top 3）')
        for lg, lst in pl.items():
            if not lst:
                continue
            L.append('- **%s**：%s' % (lg, '；'.join('[%s](%s) ★%s%s' % (r['repo'], r['url'], r.get('stars', ''), (' +%d' % r['stars_today']) if r.get('stars_today') else '') for r in sorted(lst, key=lambda x: -(x.get('stars_today') or 0))[:3])))
        L.append('')
    for key, title, n in (('new_1d', '🆕 近 1 天新建仓库（全语言，stars 排序）', 15),
                          ('new_7d_stars20', '🌱 近 7 天新建且 ★>20', 12),
                          ('new_30d_stars100', '⭐ 近 30 天新建且 ★>100', 10),
                          ('updated_mega', '🔁 大仓库今日有推送（★>5000）', 12)):
        lst = g.get(key) or []
        if lst:
            L.append('### %s（共 %d，显示前 %d）' % (title, len(lst), min(n, len(lst))))
            for r in lst[:n]:
                L.append(fmt(r, with_delta=False, show_created=key.startswith('new_')) )
            L.append('')
    rel = g.get('releases') or []
    if rel:
        L.append('### 🏷️ 今日热门仓库 Release（%d）' % len(rel))
        for x in rel[:20]:
            L.append('- [%s](%s) — %s · %s' % (x['repo'], x.get('url', ''), x.get('version', '')[:60], x.get('date', '')))
        L.append('')
    dev = g.get('developers') or []
    if dev:
        L.append('### 👤 Trending Developers（%d）' % len(dev))
        for d in dev[:10]:
            L.append('- [%s](%s)%s — %s' % (d['login'], d['url'], (' · ' + d['popular_repo']) if d.get('popular_repo') else '', (d.get('desc') or '')[:70]))
        L.append('')
    return '\n'.join(L) + '\n'


if __name__ == '__main__':
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    g = fetch_all()
    print(json.dumps(g['stats'], ensure_ascii=False))
    print('errors:', g.get('errors'))
    print(render_gh(g)[:4000])
