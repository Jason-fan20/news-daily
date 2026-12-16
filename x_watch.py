#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""X (Twitter) original-post watcher for the daily news briefing.

Why: hot lists / Google News only carry *second-hand* reports ("据 X 帖子…").
This module goes to the source:

  1. Guest profile page  https://x.com/<screen_name>  (HTML, no login) — the page embeds
     `tweet_results` JSON (full_text, rest_id, favorite_count, created_at_ms, author).
     We pull the JSON string out, unescape it and regex the tweet objects out.
     Works from a Windows / macOS / Linux host (tested 2026-12-16).
  2. fxtwitter API  https://api.fxtwitter.com/status/<id>  — single tweet, JSON:
     text, author, likes/replies/retweets/quotes/views, created_at.
  3. fxtwitter conversation  https://api.fxtwitter.com/2/conversation/<id> — the tweet + top replies
     (so LeCun's "👀" reply is fetched as a first-class item).
  4. Google News RSS `site:x.com <keyword> when:1d` — discovery when we do not know the account yet
     (returns tweet text as the title; the link is a Google redirect, so we record title only).

Config: x_watch.json  {"accounts": ["DavidSunok47", "ylecun"], "max_tweets": 20, "max_replies": 5}
History: history/x_seen.json  {tweet_id: first_seen_date}  -> marks is_new for the report.
"""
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
HIST = os.path.join(HERE, 'history')
CONF = os.path.join(HERE, 'x_watch.json')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36'
DEFAULT = {'accounts': ['DavidSunok47', 'ylecun'], 'max_tweets': 25, 'max_replies': 5}


def _get(url, timeout=20, headers=None):
    h = {'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.9'}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', errors='replace')


def _load_conf():
    try:
        c = json.load(open(CONF, encoding='utf-8'))
        d = dict(DEFAULT)
        d.update(c)
        return d
    except Exception:
        return dict(DEFAULT)


def parse_profile_html(page, screen_name):
    """Extract tweets from x.com guest profile HTML (embedded JSON string with escaped quotes)."""
    out = {}
    # the payload is a JS string literal inside <script>; unescape the common sequences
    s = page.replace('\\"', '"').replace('\\\\', '\\')
    # each tweet result block: "rest_id":"<id>",... "full_text":"..." ... "counts":{...}
    for m in re.finditer(r'"rest_id":"(\d{15,})","result":\{"__isTweetResult":"Tweet"', s):
        tid = m.group(1)
        # look forward up to the next tweet block for full_text/counts
        seg = s[m.start(): m.start() + 6000]
        n2 = re.search(r'"rest_id":"\d{15,}","result":\{"__isTweetResult":"Tweet"', seg[20:])
        if n2:
            seg = seg[:20 + n2.start()]
        ft = re.search(r'"full_text":"((?:[^"\\]|\\.)*)"', seg)
        if not ft:
            continue
        text = ft.group(1).encode('utf-8').decode('unicode_escape', errors='replace') if '\\u' in ft.group(1) else ft.group(1)
        text = text.replace('\\n', '\n')
        fav = re.search(r'"favorite_count":(\d+)', seg)
        rt = re.search(r'"retweet_count":(\d+)', seg)
        rp = re.search(r'"reply_count":(\d+)', seg)
        qt = re.search(r'"quote_count":(\d+)', seg)
        bm = re.search(r'"bookmark_count":(\d+)', seg)
        vw = re.search(r'"views":\{"count":"(\d+)"', seg) or re.search(r'"views":\{"count":"(\d+)"', s[m.start(): m.start() + 9000])
        ct = re.search(r'"created_at_ms":(\d+)', seg)
        sn = re.search(r'"screen_name":"([^"]+)"', seg)
        nm = re.search(r'"core":\{"name":"([^"]+)"', seg)
        created = ''
        if ct:
            try:
                created = datetime.datetime.fromtimestamp(int(ct.group(1)) / 1000.0, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
            except Exception:
                created = ''
        out[tid] = {
            'id': tid,
            'url': 'https://x.com/%s/status/%s' % (sn.group(1) if sn else screen_name, tid),
            'title': ' '.join(text.split())[:300],
            'text': text,
            'author_screen': sn.group(1) if sn else screen_name,
            'author_name': nm.group(1) if nm else (sn.group(1) if sn else screen_name),
            'likes': int(fav.group(1)) if fav else 0,
            'retweets': int(rt.group(1)) if rt else 0,
            'replies': int(rp.group(1)) if rp else 0,
            'quotes': int(qt.group(1)) if qt else 0,
            'bookmarks': int(bm.group(1)) if bm else 0,
            'views': int(vw.group(1)) if vw else 0,
            'created_at': created,
            'via': 'x.com guest page',
        }
    return list(out.values())


def fetch_profile(screen_name, max_tweets=25):
    page = _get('https://x.com/%s' % urllib.parse.quote(screen_name))
    tw = parse_profile_html(page, screen_name)
    # keep only the account's own tweets (the guest page also embeds retweets / quoted authors)
    own = [t for t in tw if (t.get('author_screen') or '').lower() == screen_name.lower()]
    uniq = {}
    for t in own:
        uniq.setdefault(t['id'], t)
    tw = sorted(uniq.values(), key=lambda t: -(t.get('views') or 0))
    return tw[:max_tweets]


def fetch_tweet(tweet_id):
    d = json.loads(_get('https://api.fxtwitter.com/status/%s' % tweet_id, timeout=15))
    t = d.get('tweet') or {}
    a = t.get('author') or {}
    return {
        'id': str(t.get('id', tweet_id)), 'url': t.get('url') or 'https://x.com/i/status/%s' % tweet_id,
        'title': ' '.join((t.get('text') or '').split())[:300], 'text': t.get('text') or '',
        'author_screen': a.get('screen_name', ''), 'author_name': a.get('name', ''),
        'likes': t.get('likes') or 0, 'retweets': t.get('retweets') or 0, 'replies': t.get('replies') or 0,
        'quotes': t.get('quotes') or 0, 'bookmarks': t.get('bookmarks') or 0, 'views': t.get('views') or 0,
        'created_at': t.get('created_at', ''), 'via': 'fxtwitter',
    }


def fetch_conversation(tweet_id, max_replies=5):
    """Original tweet + top replies by likes (e.g. LeCun 👀)."""
    try:
        d = json.loads(_get('https://api.fxtwitter.com/2/conversation/%s' % tweet_id, timeout=20))
    except Exception as e:
        return None, [], '%s: %s' % (type(e).__name__, e)
    st = d.get('status') or {}
    a = st.get('author') or {}
    top = {
        'id': str(st.get('id', tweet_id)), 'url': st.get('url', ''),
        'title': ' '.join((st.get('text') or '').split())[:300], 'text': st.get('text') or '',
        'author_screen': a.get('screen_name', ''), 'author_name': a.get('name', ''),
        'likes': st.get('likes') or 0, 'retweets': st.get('reposts') or 0, 'replies': st.get('replies') or 0,
        'quotes': st.get('quotes') or 0, 'bookmarks': st.get('bookmarks') or 0, 'views': st.get('views') or 0,
        'created_at': st.get('created_at', ''), 'via': 'fxtwitter conversation',
    }
    reps = []
    for r in sorted(d.get('replies') or [], key=lambda x: -(x.get('likes') or 0))[:max_replies]:
        ra = r.get('author') or {}
        reps.append({
            'id': str(r.get('id', '')), 'url': r.get('url', ''),
            'title': ' '.join((r.get('text') or '').split())[:200], 'text': r.get('text') or '',
            'author_screen': ra.get('screen_name', ''), 'author_name': ra.get('name', ''),
            'likes': r.get('likes') or 0, 'replies': r.get('replies') or 0, 'views': r.get('views') or 0,
            'created_at': r.get('created_at', ''), 'via': 'fxtwitter reply',
        })
    return top, reps, ''


def google_site_x(keyword, when='1d', limit=5):
    """Discover X posts by keyword via Google News RSS site:x.com (title = tweet text; link = Google redirect)."""
    q = urllib.parse.quote('site:x.com %s when:%s' % (keyword, when))
    url = 'https://news.google.com/rss/search?q=%s&hl=en-US&gl=US&ceid=US:en' % q
    try:
        xml = _get(url, timeout=15)
        root = ET.fromstring(xml)
    except Exception:
        return []
    out = []
    for it in root.iter('item'):
        title = (it.findtext('title') or '').strip()
        title = re.sub(r'\s+-\s+X$', '', title)
        link = (it.findtext('link') or '').strip()
        pub = (it.findtext('pubDate') or '').strip()
        out.append({'title': title, 'url': link, 'time': pub, 'via': 'Google News site:x.com'})
        if len(out) >= limit:
            break
    return out


def load_seen():
    p = os.path.join(HIST, 'x_seen.json')
    try:
        return json.load(open(p, encoding='utf-8'))
    except Exception:
        return {}


def save_seen(seen):
    os.makedirs(HIST, exist_ok=True)
    json.dump(seen, open(os.path.join(HIST, 'x_seen.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=0)


def run(conf=None, top_ids=None):
    """Fetch watched accounts' latest posts, annotate is_new, fetch conversations for top posts."""
    conf = conf or _load_conf()
    today = datetime.date.today().strftime('%Y-%m-%d')
    seen = load_seen()
    accounts = conf.get('accounts') or []
    max_tweets = int(conf.get('max_tweets', 25))
    max_replies = int(conf.get('max_replies', 5))
    posts, errs = {}, {}
    def work(acc):
        try:
            return acc, fetch_profile(acc, max_tweets), ''
        except Exception as e:
            return acc, [], '%s: %s' % (type(e).__name__, e)
    with cf.ThreadPoolExecutor(min(6, max(1, len(accounts)))) as ex:
        for acc, tw, err in ex.map(work, accounts):
            if err:
                errs[acc] = err
            for t in tw:
                posts.setdefault(t['id'], t)
    # conversations for the biggest posts (by views) of today or explicit ids
    cand = sorted(posts.values(), key=lambda t: -(t.get('views') or 0))
    if top_ids:
        conv_ids = list(top_ids)
    else:
        conv_ids = [t['id'] for t in cand[: int(conf.get('conversations', 2))]]
    conversations = {}
    def cwork(tid):
        return tid, fetch_conversation(tid, max_replies)
    if conv_ids:
        with cf.ThreadPoolExecutor(min(4, len(conv_ids))) as ex:
            for tid, (top, reps, err) in ex.map(cwork, conv_ids):
                if err:
                    errs['conv:' + tid] = err
                    continue
                if top:
                    posts.setdefault(tid, top)
                conversations[tid] = {'top': top, 'replies': reps}
    for t in posts.values():
        if t['id'] not in seen:
            seen[t['id']] = today
            t['is_new'] = True
        else:
            t['is_new'] = False
    save_seen(seen)
    result = {
        'generated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'accounts': accounts,
        'errors': errs,
        'posts': list(posts.values()),
        'conversations': conversations,
    }
    return result


if __name__ == '__main__':
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    t0 = time.time()
    r = run()
    print('accounts=%s posts=%d conv=%d errs=%s elapsed=%.1fs' % (r['accounts'], len(r['posts']), len(r['conversations']), r['errors'], time.time() - t0))
    for t in sorted(r['posts'], key=lambda x: -(x.get('views') or 0))[:10]:
        print('  %-18s %8d views  %s  %s' % ('@' + t['author_screen'], t.get('views') or 0, 'NEW' if t.get('is_new') else '   ', t['title'][:90]))
