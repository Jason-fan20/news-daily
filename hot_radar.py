#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Keyword radar for the daily news briefing.

The fixed feed lists (Hacker News top, Weibo hot search, ...) miss stories that are hot but
not on the front page of any single source (e.g. the 2026-12-13 "solved JEPA" claim).
This module searches by topic keywords instead:

  * Google News RSS  q=<query> when:3d   (zh-CN / en-US editions)
  * Hacker News Algolia search           (last N days, points > 20)

It returns a list of items shaped like the skill's items (source/title/url/time/heat/topic),
each tagged with the topic id + query that found it.  Read-only, no credentials.
"""
import concurrent.futures
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
H = {"User-Agent": UA}

GNEWS_ZH = "https://news.google.com/rss/search?q={q}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
GNEWS_EN = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


def load_topics(path=None):
    p = path or os.path.join(HERE, 'topics.json')
    return json.load(open(p, encoding='utf-8')).get('topics', [])


def _parse_google_news(xml_text, topic_id, cap=15):
    out = []
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return out
    for it in root.iter('item'):
        title = (it.findtext('title') or '').strip()
        link = (it.findtext('link') or '').strip()
        pub = (it.findtext('pubDate') or '').strip()
        src = it.find('source')
        source_name = (src.text or '').strip() if src is not None else 'Google News'
        desc = re.sub(r'<[^>]+>', ' ', it.findtext('description') or '')
        desc = re.sub(r'\s+', ' ', desc).strip()
        if not title:
            continue
        if len(out) >= cap:
            break
        out.append({
            'source': 'Google News',
            'publisher': source_name,
            'title': title,
            'url': link,
            'time': pub,
            'heat': '',
            'summary': desc[:220],
            'topic': topic_id,
            'radar': True,
        })
    return out


def _google_news(query, topic_id, when='3d'):
    q = urllib.parse.quote('%s when:%s' % (query, when))
    items = []
    for url in (GNEWS_ZH.format(q=q), GNEWS_EN.format(q=q)):
        try:
            r = requests.get(url, headers=H, timeout=15)
            if r.status_code == 200:
                items.extend(_parse_google_news(r.text, topic_id))
        except Exception as e:
            print('[radar] google news failed: %s (%s)' % (query, type(e).__name__))
    return items


def _hn_search(query, topic_id, days=3, min_points=20):
    ts = int(time.time()) - days * 86400
    url = ('http://hn.algolia.com/api/v1/search?query=%s&tags=story&numericFilters=created_at_i>%d,points>%d&hitsPerPage=15'
           % (urllib.parse.quote(query), ts, min_points))
    out = []
    # NOTE (2026-12-16): on some institutional networks the whole HN domain family is DNS-interdicted
    # by Infoblox (307 redirect / all dead) -> HN search simply returns 0 there; the Google News part of
    # the radar still works. On normal hosts it works fine.
    try:
        r = requests.get(url, headers=H, timeout=15)
        if r.status_code != 200 or 'json' not in r.headers.get('content-type', ''):
            print('[radar] hn search blocked/non-json: %s (%s)' % (query, r.status_code))
            return out
        data = r.json()
    except Exception as e:
        print('[radar] hn search failed: %s (%s)' % (query, type(e).__name__))
        return out
    for h in data.get('hits', []):
        title = h.get('title') or ''
        if not title:
            continue
        out.append({
            'source': 'Hacker News (search)',
            'publisher': 'Hacker News',
            'title': title,
            'url': h.get('url') or ('https://news.ycombinator.com/item?id=%s' % h.get('objectID')),
            'hn_url': 'https://news.ycombinator.com/item?id=%s' % h.get('objectID'),
            'time': h.get('created_at', ''),
            'heat': '%s points' % h.get('points', 0),
            'summary': '',
            'topic': topic_id,
            'radar': True,
        })
    return out


def _title_key(t):
    """Normalized title for de-dup across Google News editions / languages."""
    t = (t or '').lower()
    t = re.sub(r'\s*-\s*[^-]{2,30}$', '', t)        # strip ' - Publisher' suffix from Google News titles
    t = re.sub(r'[^0-9a-z一-鿿]+', '', t)
    return t[:80]


_JUNK_RE = re.compile(r'(price today|market cap|to eth|to sol|exchange rate|historical data|\bswap\b|crypto|precio|kurs|ticker|\$JEPA|coin)', re.I)


def _junk(it):
    """Drop crypto-ticker / price-tracker spam that keyword search picks up (e.g. 'JEPA Price Today')."""
    blob = (it.get('title') or '') + ' ' + (it.get('summary') or '') + ' ' + (it.get('url') or '')
    return bool(_JUNK_RE.search(blob))


def _matches(it, tp):
    """Keep only items whose title/summary hit at least one of the topic's match keywords
    (if the topic defines any). Stops e.g. '世界模型' news from landing in the JEPA topic."""
    kws = tp.get('match') or []
    if not kws:
        return True
    blob = ((it.get('title') or '') + ' ' + (it.get('summary') or '')).lower()
    return any(k.lower() in blob for k in kws)


def fetch_radar(topics=None, when='3d', days=3, min_points=20, max_per_topic=40, workers=12):
    topics = topics or load_topics()
    jobs = []   # (tp, query)
    for tp in topics:
        for q in tp.get('queries', []):
            jobs.append((tp, q))
    results = {}
    def work(tp, q):
        got = _google_news(q, tp['id'], when=when)
        got += _hn_search(q, tp['id'], days=days, min_points=min_points)
        return tp['id'], q, got
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(work, tp, q) for tp, q in jobs]
        for f in concurrent.futures.as_completed(futs):
            try:
                tid, q, got = f.result()
            except Exception as e:
                print('[radar] job failed: %s' % e)
                continue
            results.setdefault(tid, []).extend(got)
    all_items = []
    for tp in topics:
        tid = tp['id']
        got = [it for it in results.get(tid, []) if _matches(it, tp) and not _junk(it)]
        seen, uniq = set(), []
        for it in got:
            k = _title_key(it['title'])
            if not k or k in seen:
                continue
            seen.add(k)
            uniq.append(it)
        if max_per_topic and len(uniq) > max_per_topic:
            uniq = uniq[:max_per_topic]
        all_items.extend(uniq)
        print('[radar] topic %-16s items=%d' % (tid, len(uniq)))
    return all_items


if __name__ == '__main__':
    import sys
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    items = fetch_radar()
    print('total radar items', len(items))
    for it in items[:12]:
        print(' -', it['topic'], '|', it['publisher'][:18], '|', it['title'][:60], '|', it['time'][:22])
