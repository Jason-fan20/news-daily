#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Whole-world / all-domain radar for the daily news briefing.

Why (2026-12-16, researcher): the v3 feed was AI/tech-heavy — audio → 科技/财经 → 国际 → 消费热榜,
but there was NO sports / entertainment / science(健康) / world-politics(多语种) / global-trends layer.

What this does (all read-only public RSS, no credentials, concurrent):
  1. Google News topic headlines (9 sections x several locales):
       topics  WORLD / NATION / BUSINESS / TECHNOLOGY / ENTERTAINMENT / SPORTS / SCIENCE / HEALTH
       locales en-US, zh-CN, zh-TW, ja, ko, fr, de, es, ar, hi  (whichever return 200)
     -> section + 1 item per publisher (top 12) per section, deduped by normalized title.
  2. Google Trends daily trending RSS `trends.google.com/trending/rss?geo=<CC>` for ~40 countries
     -> "world pulse": what each country is searching right now (title, approx_traffic, first news source).
  3. International / regional outlets RSS (world + domain):
       BBC (world / business / entertainment / health / science / uk / sport), Guardian (world/business/sport/
       football/film/music/tech/science/health/us/uk), NYT (world/business/politics/arts/science/health/tech),
       CNN world, Sky world/sports/business, France24, Al Jazeera, NPR, DW (failed), WSJ world, FT world,
       CNBC top, SCMP (main/china/hk), CNA, ABC-AU, CBC world, Le Monde world, Spiegel, Zeit, Welt, El Mundo,
       Folha, Globo, Strait Times, Bangkok Post, RTHK, AA, Yonhap, NHK, The Hindu, Times of India, CNN,
       Yahoo Sports, CBS Sports, Guardian football, Variety, Hollywood Reporter, Rolling Stone, Pitchfork,
       ScienceDaily, Phys.org, NASA, Space.com, STAT News, WHO, ReliefWeb (humanitarian), USGS (quakes).
  4. Each item is tagged with a `domain` (时政 / 财经 / 体育 / 娱乐 / 科学 / 健康 / 科技 / 社会 / 灾难 / 热搜) via
     source metadata + keyword classifier, and returned in one list (shaped like the other radar items:
     source / publisher / title / url / time / heat / summary / domain / world=True).

Output: reports/<date>/world.json {"sections": {...}, "trends": [...], "domains": counts, "items": [...]}
and a markdown renderer `render_world(...)` appended to daily.md as 「🌍 世界雷达（全领域）」.
"""
import collections
import concurrent.futures as cf
import datetime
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

GNEWS = 'https://news.google.com/rss/headlines/section/topic/{topic}?hl={hl}&gl={gl}&ceid={ceid}'

# (topic, 中文section名, locale list)
GNEWS_TOPICS = [
    ('WORLD', '国际时政', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans'), ('zh-TW', 'TW', 'TW:zh-Hant'), ('ja', 'JP', 'JP:ja'), ('ko', 'KR', 'KR:ko'), ('fr', 'FR', 'FR:fr'), ('de', 'DE', 'DE:de'), ('es', 'ES', 'ES:es'), ('ar', 'AE', 'AE:ar'), ('hi', 'IN', 'IN:hi')]),
    ('NATION', '国内时政', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans')]),
    ('BUSINESS', '财经商业', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans'), ('ja', 'JP', 'JP:ja'), ('de', 'DE', 'DE:de')]),
    ('TECHNOLOGY', '科技', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans')]),
    ('ENTERTAINMENT', '娱乐文化', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans'), ('ja', 'JP', 'JP:ja'), ('ko', 'KR', 'KR:ko')]),
    ('SPORTS', '体育', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans'), ('ja', 'JP', 'JP:ja'), ('es', 'ES', 'ES:es')]),
    ('SCIENCE', '科学', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans')]),
    ('HEALTH', '健康医学', [('en-US', 'US', 'US:en'), ('zh-CN', 'CN', 'CN:zh-Hans')]),
]

TRENDS_GEOS = ['US', 'GB', 'CA', 'AU', 'DE', 'FR', 'ES', 'IT', 'NL', 'SE', 'PL', 'RU', 'TR', 'IL', 'AE', 'SA', 'EG', 'NG', 'ZA', 'IN', 'PK', 'BD', 'LK', 'ID', 'SG', 'MY', 'TH', 'VN', 'PH', 'JP', 'KR', 'HK', 'TW', 'BR', 'MX', 'AR', 'CL', 'CO', 'NZ', 'IE', 'CH', 'AT', 'BE', 'DK', 'NO', 'FI', 'PT', 'GR']
GEO_NAME = {'US': '美国', 'GB': '英国', 'CA': '加拿大', 'AU': '澳大利亚', 'DE': '德国', 'FR': '法国', 'ES': '西班牙', 'IT': '意大利', 'NL': '荷兰', 'SE': '瑞典', 'PL': '波兰', 'RU': '俄罗斯', 'TR': '土耳其', 'IL': '以色列', 'AE': '阿联酋', 'SA': '沙特', 'EG': '埃及', 'NG': '尼日利亚', 'ZA': '南非', 'IN': '印度', 'PK': '巴基斯坦', 'BD': '孟加拉国', 'LK': '斯里兰卡', 'ID': '印尼', 'SG': '新加坡', 'MY': '马来西亚', 'TH': '泰国', 'VN': '越南', 'PH': '菲律宾', 'JP': '日本', 'KR': '韩国', 'HK': '香港', 'TW': '台湾', 'BR': '巴西', 'MX': '墨西哥', 'AR': '阿根廷', 'CL': '智利', 'CO': '哥伦比亚', 'NZ': '新西兰', 'IE': '爱尔兰', 'CH': '瑞士', 'AT': '奥地利', 'BE': '比利时', 'DK': '丹麦', 'NO': '挪威', 'FI': '芬兰', 'PT': '葡萄牙', 'GR': '希腊'}

# (display name, domain, url) — world / domain outlets by region
OUTLETS = [
    # 国际时政 (world)
    ('BBC World', '时政', 'https://feeds.bbci.co.uk/news/world/rss.xml'),
    ('BBC UK', '时政', 'https://feeds.bbci.co.uk/news/uk/rss.xml'),
    ('Guardian World', '时政', 'https://www.theguardian.com/world/rss'),
    ('Guardian US', '时政', 'https://www.theguardian.com/us-news/rss'),
    ('Guardian UK', '时政', 'https://www.theguardian.com/uk-news/rss'),
    ('NYT World', '时政', 'https://rss.nytimes.com/services/xml/rss/nyt/World.xml'),
    ('NYT Politics', '时政', 'https://rss.nytimes.com/services/xml/rss/nyt/Politics.xml'),
    ('CNN World', '时政', 'http://rss.cnn.com/rss/edition_world.rss'),
    ('Sky News World', '时政', 'https://feeds.skynews.com/feeds/rss/world.xml'),
    ('France 24', '时政', 'https://www.france24.com/en/rss'),
    ('France 24 World', '时政', 'https://www.france24.com/en/world/rss'),
    ('Al Jazeera', '时政', 'https://www.aljazeera.com/xml/rss/all.xml'),
    ('NPR News', '时政', 'https://feeds.npr.org/1001/rss.xml'),
    ('WSJ World', '时政', 'https://feeds.a.dj.com/rss/RSSWorldNews.xml'),
    ('FT World', '时政', 'https://www.ft.com/world?format=rss'),
    ('ABC Australia', '时政', 'https://www.abc.net.au/news/feed/51120/rss.xml'),
    ('CBC World', '时政', 'https://www.cbc.ca/webfeed/rss/rss-world'),
    ('Le Monde World', '时政', 'https://www.lemonde.fr/en/international/rss_full.xml'),
    ('Spiegel Intl', '时政', 'https://www.spiegel.de/international/index.rss'),
    ('Zeit', '时政', 'https://newsfeed.zeit.de/index'),
    ('Welt', '时政', 'https://www.welt.de/feeds/topnews.rss'),
    ('El Mundo', '时政', 'https://e00-elmundo.uecdn.es/elmundo/rss/portada.xml'),
    ('Folha', '时政', 'https://feeds.folha.uol.com.br/emcimadahora/rss091.xml'),
    ('G1 Globo', '时政', 'https://g1.globo.com/rss/g1/'),
    ('Straits Times', '时政', 'https://www.straitstimes.com/news/world/rss.xml'),
    ('Bangkok Post', '时政', 'https://www.bangkokpost.com/rss/data/topstories.xml'),
    ('SCMP', '时政', 'https://www.scmp.com/rss/91/feed'),
    ('RTHK', '时政', 'https://rthk9.rthk.hk/rthk/news/rss/e_expressnews_einternational.xml'),
    ('Anadolu', '时政', 'https://www.aa.com.tr/en/rss/default?cat=world'),
    ('Yonhap', '时政', 'https://en.yna.co.kr/RSS/news.xml'),
    ('NHK', '时政', 'https://www3.nhk.or.jp/rss/news/cat0.xml'),
    ('The Hindu', '时政', 'https://www.thehindu.com/news/international/feeder/default.rss'),
    ('Times of India', '时政', 'https://timesofindia.indiatimes.com/rssfeedstopstories.cms'),
    # 财经商业
    ('BBC Business', '财经', 'https://feeds.bbci.co.uk/news/business/rss.xml'),
    ('Guardian Business', '财经', 'https://www.theguardian.com/uk/business/rss'),
    ('NYT Business', '财经', 'https://rss.nytimes.com/services/xml/rss/nyt/Business.xml'),
    ('CNBC Top', '财经', 'https://www.cnbc.com/id/100003114/device/rss/rss.html'),
    ('Sky Business', '财经', 'https://feeds.skynews.com/feeds/rss/business.xml'),
    # 体育
    ('BBC Sport', '体育', 'https://feeds.bbci.co.uk/sport/rss.xml?edition=uk'),
    ('Guardian Sport', '体育', 'https://www.theguardian.com/uk/sport/rss'),
    ('Guardian Football', '体育', 'https://www.theguardian.com/football/rss'),
    ('Sky Sports', '体育', 'https://feeds.skynews.com/feeds/rss/sports.xml'),
    ('Yahoo Sports', '体育', 'https://sports.yahoo.com/rss/'),
    ('CBS Sports', '体育', 'https://www.cbssports.com/rss/headlines/'),
    # 娱乐文化
    ('BBC Entertainment', '娱乐', 'https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml'),
    ('Guardian Film', '娱乐', 'https://www.theguardian.com/film/rss'),
    ('Guardian Music', '娱乐', 'https://www.theguardian.com/music/rss'),
    ('NYT Arts', '娱乐', 'https://rss.nytimes.com/services/xml/rss/nyt/Arts.xml'),
    ('Variety', '娱乐', 'https://variety.com/feed/'),
    ('Hollywood Reporter', '娱乐', 'https://www.hollywoodreporter.com/feed/'),
    ('Rolling Stone', '娱乐', 'https://www.rollingstone.com/feed/'),
    ('Pitchfork', '娱乐', 'https://pitchfork.com/rss/news/'),
    # 科学
    ('BBC Science', '科学', 'https://feeds.bbci.co.uk/news/science_and_environment/rss.xml'),
    ('Guardian Science', '科学', 'https://www.theguardian.com/science/rss'),
    ('NYT Science', '科学', 'https://rss.nytimes.com/services/xml/rss/nyt/Science.xml'),
    ('ScienceDaily', '科学', 'https://www.sciencedaily.com/rss/top/science.xml'),
    ('Phys.org', '科学', 'https://phys.org/rss-feed/'),
    ('NASA', '科学', 'https://www.nasa.gov/feed/'),
    ('Space.com', '科学', 'https://www.space.com/feeds/all'),
    # 健康医学
    ('BBC Health', '健康', 'https://feeds.bbci.co.uk/news/health/rss.xml'),
    ('Guardian Health', '健康', 'https://www.theguardian.com/society/health/rss'),
    ('NYT Health', '健康', 'https://rss.nytimes.com/services/xml/rss/nyt/Health.xml'),
    ('STAT News', '健康', 'https://www.statnews.com/feed/'),
    ('WHO', '健康', 'https://www.who.int/rss-feeds/news-english.xml'),
    # 科技（补充非 AI 科技）
    ('Guardian Tech', '科技', 'https://www.theguardian.com/uk/technology/rss'),
    ('NYT Tech', '科技', 'https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml'),
    ('Ars Technica', '科技', 'https://feeds.arstechnica.com/arstechnica/index'),
    ('TechCrunch', '科技', 'https://techcrunch.com/feed/'),
    ('Wired', '科技', 'https://www.wired.com/feed/rss'),
    # 灾难/人道
    ('ReliefWeb', '灾难', 'https://reliefweb.int/updates/rss.xml'),
    ('USGS Quakes', '灾难', 'https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_week.atom'),
]

DISASTER_RE = re.compile(r'(earthquake|quake|tsunami|flood|cyclone|hurricane|typhoon|wildfire|eruption|volcano|landslide|drought|famine|epidemic|cholera|ebola|outbreak|storm|tornado|heatwave|blizzard|地震|洪水|台风|山火|火山|滑坡|干旱|饥荒|疫情|暴雨|暴雪|泥石流)', re.I)

DOMAIN_ORDER = ['时政', '财经', '体育', '娱乐', '科学', '健康', '科技', '灾难', '热搜']
DOMAIN_ICON = {'时政': '🌐', '财经': '💹', '体育': '⚽', '娱乐': '🎬', '科学': '🔬', '健康': '🏥', '科技': '💻', '灾难': '⚠️', '热搜': '🔥'}


def _fetch(url, timeout=15):
    req = urllib.request.Request(url, headers=H)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _strip_html(s):
    s = re.sub(r'<[^>]+>', ' ', s or '')
    s = s.replace('&nbsp;', ' ').replace('&amp;', '&').replace('&#39;', "'").replace('&quot;', '"')
    return re.sub(r'\s+', ' ', s).strip()


def _parse_rss(raw, cap=None):
    """Generic RSS 2.0 parser using stdlib ElementTree (handles namespaces loosely)."""
    out = []
    try:
        root = ET.fromstring(raw)
    except Exception:
        return out
    for it in root.iter('item'):
        title = (it.findtext('title') or '').strip()
        link = (it.findtext('link') or '').strip()
        pub = (it.findtext('pubDate') or '').strip()
        desc = _strip_html(it.findtext('description') or '')
        if title:
            out.append({'title': _strip_html(title), 'url': link, 'time': pub, 'summary': desc[:200]})
        if cap and len(out) >= cap:
            break
    if not out:
        # Atom feed (USGS earthquakes, etc.)
        ns = {'a': 'http://www.w3.org/2005/Atom'}
        for it in root.iter('{http://www.w3.org/2005/Atom}entry'):
            title = (it.findtext('a:title', default='', namespaces=ns) or '').strip()
            link = ''
            for l in it.findall('a:link', ns):
                if l.get('href'):
                    link = l.get('href'); break
            pub = (it.findtext('a:updated', default='', namespaces=ns) or it.findtext('a:published', default='', namespaces=ns) or '').strip()
            desc = _strip_html(it.findtext('a:summary', default='', namespaces=ns) or '')
            if title:
                out.append({'title': _strip_html(title), 'url': link, 'time': pub, 'summary': desc[:200]})
            if cap and len(out) >= cap:
                break
    return out


def _norm_title(t):
    t = (t or '').lower()
    t = re.sub(r'\s+-\s+[^-]{2,40}$', '', t)   # Google News ' - Publisher' suffix
    t = re.sub(r'[^0-9a-z一-鿿ぁ-んァ-ヶ가-힣]+', '', t)
    return t[:70]


def fetch_gnews_topic(topic, locs, per_locale=20):
    items = []
    per = []
    for hl, gl, ceid in locs:
        url = GNEWS.format(topic=topic, hl=hl, gl=gl, ceid=ceid)
        raw = None
        for attempt in range(2):
            try:
                raw = _fetch(url, timeout=15)
                break
            except Exception as e:
                if '429' in str(e) and attempt == 0:
                    time.sleep(1.2)
                    continue
                items.append({'_err': '%s %s %s' % (hl, type(e).__name__, str(e)[:60])})
        if raw is None:
            continue
        try:
            loc_items = []
            for it in _parse_rss(raw, cap=per_locale):
                src = ''
                m = re.search(r'\s-\s([^-]{2,40})$', it['title'])
                if m:
                    src = m.group(1).strip()
                loc_items.append({'title': it['title'], 'url': it['url'], 'time': it['time'], 'summary': it['summary'], 'publisher': src or 'Google News', 'locale': hl})
            per.append(loc_items)
        except Exception as e:
            items.append({'_err': '%s %s %s' % (hl, type(e).__name__, str(e)[:60])})
    # round-robin across locales so a single locale (en-US) does not dominate the top
    for i in range(max([len(x) for x in per] or [0])):
        for loc_items in per:
            if i < len(loc_items):
                items.append(loc_items[i])
    return [x for x in items if '_err' not in x], [x['_err'] for x in items if '_err' in x]


def fetch_trends(geo, timeout=15):
    raw = None
    err = ''
    for attempt in range(3):
        try:
            raw = _fetch('https://trends.google.com/trending/rss?geo=%s' % geo, timeout=timeout).decode('utf-8', errors='replace')
            break
        except Exception as e:
            err = '%s: %s' % (geo, e)
            if '429' in str(e):
                time.sleep(1.5 * (attempt + 1))
                continue
            break
    if raw is None:
        return [], err
    out = []
    for m in re.finditer(r'<item>(.*?)</item>', raw, re.S):
        blk = m.group(1)
        t = re.search(r'<title>(.*?)</title>', blk, re.S)
        tr = re.search(r'<ht:approx_traffic>(.*?)</ht:approx_traffic>', blk, re.S)
        pd = re.search(r'<pubDate>(.*?)</pubDate>', blk, re.S)
        ni = re.search(r'<ht:news_item_title>(.*?)</ht:news_item_title>', blk, re.S)
        nis = re.search(r'<ht:news_item_source>(.*?)</ht:news_item_source>', blk, re.S)
        niu = re.search(r'<ht:news_item_url>(.*?)</ht:news_item_url>', blk, re.S)
        if not t:
            continue
        out.append({
            'geo': geo, 'geo_name': GEO_NAME.get(geo, geo),
            'title': _strip_html(t.group(1)), 'traffic': (tr.group(1).strip() if tr else ''),
            'time': (pd.group(1).strip() if pd else ''),
            'news_title': _strip_html(ni.group(1)) if ni else '',
            'news_source': _strip_html(nis.group(1)) if nis else '',
            'url': (niu.group(1).strip() if niu else 'https://trends.google.com/trending?geo=%s' % geo),
        })
    return out, ''


def _outlet_worker(name, domain, url, limit=10):
    try:
        raw = _fetch(url, timeout=15)
        its = _parse_rss(raw, cap=limit)
        return name, domain, url, its, ''
    except Exception as e:
        return name, domain, url, [], '%s: %s' % (type(e).__name__, str(e)[:70])


def fetch_all(workers=24, trends_geos=None, with_trends=True):
    t0 = time.time()
    trends_geos = trends_geos or TRENDS_GEOS
    # ---- 1) Google News topics ----
    sections, items, errors = {}, [], {}
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fetch_gnews_topic, tp, locs): (tp, label) for tp, label, locs in GNEWS_TOPICS}
        for f in cf.as_completed(futs):
            tp, label = futs[f]
            try:
                got, errs = f.result()
            except Exception as e:
                got, errs = [], ['%s: %s' % (type(e).__name__, e)]
            # dedupe by normalized title, keep first locale (en-US first for en topics)
            seen, uniq = set(), []
            for it in got:
                k = _norm_title(it['title'])
                if not k or k in seen:
                    continue
                seen.add(k)
                it['domain'] = {'WORLD': '时政', 'NATION': '时政', 'BUSINESS': '财经', 'TECHNOLOGY': '科技', 'ENTERTAINMENT': '娱乐', 'SPORTS': '体育', 'SCIENCE': '科学', 'HEALTH': '健康'}.get(tp, '时政')
                it['section'] = label
                it['source'] = 'Google News·%s' % label
                it['world'] = True
                uniq.append(it)
            sections[label] = {'topic': tp, 'items': uniq[:60], 'n_raw': len(got)}
            items.extend([dict(it, _kind='topic') for it in uniq[:60]])
            if errs:
                errors['gnews:' + label] = errs[:3]
    # ---- 2) outlets ----
    outlet_items = []
    with cf.ThreadPoolExecutor(workers) as ex:
        for name, domain, url, its, err in ex.map(lambda a: _outlet_worker(*a), OUTLETS):
            if err:
                errors['outlet:' + name] = err
                continue
            for it in its:
                if domain == '灾难' and name != 'USGS Quakes' and not DISASTER_RE.search(it.get('title', '') + ' ' + it.get('summary', '')):
                    continue  # reliefweb situation reports are mostly routine updates; keep only real disaster events
                it.update({'source': name, 'publisher': name, 'domain': domain, 'world': True, '_kind': 'outlet'})
                outlet_items.append(it)
    # ---- 3) Google Trends ----
    trends = []
    if with_trends:
        with cf.ThreadPoolExecutor(4) as ex:   # Google Trends rate-limits hard above ~4 concurrent
            futs = {ex.submit(fetch_trends, g): g for g in trends_geos}
            for f in cf.as_completed(futs):
                g = futs[f]
                try:
                    got, err = f.result()
                except Exception as e:
                    got, err = [], str(e)
                if err:
                    errors['trends:' + g] = err[:80]
                trends.extend(got)
    # domain counts (items only, not trends)
    domains = collections.Counter(it['domain'] for it in items + outlet_items)
    result = {
        'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'elapsed_sec': round(time.time() - t0, 1),
        'sections': {k: {'topic': v['topic'], 'n': len(v['items']), 'titles': [x['title'] for x in v['items'][:12]]} for k, v in sections.items()},
        'outlet_counts': dict(collections.Counter(it['source'] for it in outlet_items)),
        'domains': dict(domains),
        'trends': trends,
        'errors': errors,
        'items': [it for it in items if '_kind' in it] + outlet_items,
    }
    return result


def render_world(w, top_trends_per_geo=3, topic_titles=10):
    """Markdown block for daily.md: all-domain world radar."""
    lines = []
    lines.append('## 🌍 世界雷达（全领域 · 多语种）')
    lines.append('')
    lines.append('> 覆盖 %d 个领域（%s），Google News 8 大主题 × 多语种 + %d 个国际/区域媒体 RSS + Google Trends %d 个国家/地区实时热搜。' % (
        len([d for d in DOMAIN_ORDER if w['domains'].get(d)]), ' / '.join(DOMAIN_ORDER), len(OUTLETS), len({t['geo'] for t in w.get('trends', [])})))
    lines.append('')
    lines.append('| 领域 | 条数 |')
    lines.append('|---|---|')
    for d in DOMAIN_ORDER:
        if w['domains'].get(d):
            lines.append('| %s %s | %d |' % (DOMAIN_ICON.get(d, ''), d, w['domains'][d]))
    lines.append('')
    # per-domain headlines: top from topic sections + outlets
    by_domain = collections.defaultdict(list)
    for it in w.get('items', []):
        by_domain[it.get('domain', '时政')].append(it)
    for d in ['体育', '娱乐', '科学', '健康', '财经', '时政', '灾难']:
        arr = by_domain.get(d)
        if not arr:
            continue
        # prefer Google News topic items (already top headlines) then outlets, dedupe titles
        seen, picked = set(), []
        g = [x for x in arr if str(x.get('source', '')).startswith('Google News')]
        o = [x for x in arr if not str(x.get('source', '')).startswith('Google News')]
        # alternate topic headline / outlet headline; within Google News keep the locale round-robin order
        arr2 = []
        for i in range(max(len(g), len(o))):
            if i < len(g):
                arr2.append(g[i])
            if i < len(o):
                arr2.append(o[i])
        for x in arr2:
            k = _norm_title(x['title'])
            if k in seen:
                continue
            seen.add(k)
            picked.append(x)
            if len(picked) >= topic_titles:
                break
        lines.append('### %s %s（%d 条）' % (DOMAIN_ICON.get(d, ''), d, len(arr)))
        for x in picked:
            loc = (' · ' + x.get('locale', '')) if x.get('locale') and x['locale'] != 'en-US' else ''
            lines.append('- [%s](%s) — %s%s' % (x['title'][:110].replace('\n', ' '), x.get('url', ''), x.get('source', ''), loc))
        lines.append('')
    # trends
    tr = w.get('trends') or []
    if tr:
        lines.append('### 🔥 世界实时热搜（Google Trends，按国家/地区）')
        lines.append('')
        by_geo = collections.defaultdict(list)
        for t in tr:
            by_geo[t['geo']].append(t)
        for g in [x for x in TRENDS_GEOS if x in by_geo]:
            arr = by_geo[g][:top_trends_per_geo]
            parts = []
            for t in arr:
                parts.append('%s（%s）' % (t['title'], t.get('traffic', '').replace('+', '+')))
            lines.append('- **%s %s**：%s' % (GEO_NAME.get(g, g), g, '；'.join(parts)))
        lines.append('')
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    w = fetch_all()
    print('elapsed %.1fs items=%d trends=%d errors=%d' % (w['elapsed_sec'], len(w['items']), len(w['trends']), len(w['errors'])))
    print('domains:', w['domains'])
    print('sections:', {k: v['n'] for k, v in w['sections'].items()})
    print('errors:', list(w['errors'].items())[:8])
    for t in w['trends'][:5]:
        print('  trend', t['geo'], t['title'], t['traffic'])
