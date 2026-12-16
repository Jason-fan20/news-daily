#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""arXiv full daily harvest + history backfill into a local SQLite DB (run it on any Linux / macOS / Windows box with outbound HTTPS).

Motivation (2026-12-16): "Can we get ALL daily arXiv papers plus the past stretch of papers into a database and turn them into useful signals?"

Facts discovered (2026-12-16):
  * arXiv Atom API `export.arxiv.org/api/query?search_query=submittedDate:[YYYYMMDDHHMM+TO+YYYYMMDDHHMM]`
    returns ALL categories of a day (2026-12-14 = 2071 papers; 30 days 11-16..12-15 = 44,130).
    Paging: max_results=200 per page; deep paging stops at ~start=2000 → split any day into windows by
    category (cat:X+AND+submittedDate) or by 6-hour slices when a day exceeds 2000.
    Rate: arXiv asks ~3 s between calls; 3-way concurrency worked but be polite → throttle 0.35 s + retry.
  * `rss.arxiv.org/rss/<cat>` only carries the latest announcement day (~751 for cs.AI) → good for "today new" list,
    but the API by submittedDate is the authoritative full archive by submission time.
  * OpenAlex `works?filter=primary_location.source.id:S4306400194,from_publication_date:..,to_publication_date:..,cited_by_count:>N`
    gives citation counts for recent arXiv papers (mesh with arxiv_id) — our "impact" signal over the past window.

Storage: SQLite `arxiv.db` (WAL) under <repo>/data/ on the machine that runs it (or pass --db).
  papers(arxiv_id PK, version, title, abstract, authors(json), primary_cat, cats(json), published, updated,
         submitted_date, doi, journal_ref, comment, source_url, kw_score, ai_relevant, first_seen, last_seen)
  cites(arxiv_id PK, cited_by_count, date)
  meta(k, v)

Usage:
  python3 arxiv_harvest.py --days 30            # backfill last N days (today-1 .. today-N)
  python3 arxiv_harvest.py --date 2026-12-14    # one submission day
  python3 arxiv_harvest.py --since 2026-11-16 --until 2026-12-15
  python3 arxiv_harvest.py --update-cites       # refresh OpenAlex citations for stored last-30d papers
  python3 arxiv_harvest.py --stats
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
DB_PATH = os.path.join(DATA, 'arxiv.db')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36'
API = ('https://export.arxiv.org/api/query?search_query=%s&start=%d&max_results=%d'
       '&sortBy=submittedDate&sortOrder=ascending')
PAGE = 200
DAY_CAP = 2000           # API deep-paging cap observed ~start=2000
SLEEP = 0.35             # politeness between API calls (per thread)
RETRIES = 4

# ---- keyword scoring (same signal list as ai_radar) ----
KW = {
    'agent': 3, 'agents': 3, 'agentic': 3, 'tool use': 2, 'multi-agent': 3, 'reasoning': 2,
    'reinforcement learning': 2, 'verifiable reward': 3, 'test-time': 3, 'scaling law': 3, 'scaling laws': 3,
    'world model': 3, 'world models': 3, 'jepa': 3, 'diffusion': 2, 'flow matching': 2, 'llm': 1,
    'language model': 1, 'large language': 1, 'foundation model': 2, 'multimodal': 2, 'vlm': 2,
    'vision-language': 2, 'embodied': 3, 'robot': 2, 'robotics': 2, 'vla': 3, 'humanoid': 3,
    'manipulation': 2, 'benchmark': 1, 'dataset': 1, 'open-source': 2, 'open source': 2, 'pretraining': 2,
    'post-training': 3, 'distillation': 2, 'mixture of experts': 3, 'moe': 2, 'kernel': 1,
    'gpu': 1, 'efficient': 1, 'long context': 2, 'memory': 1, 'retrieval': 2, 'rag': 2, 'interpretability': 2,
    'alignment': 2, 'safety': 1, 'jailbreak': 2, 'evaluation': 1, 'code generation': 2, 'coding agent': 3,
    'computer use': 3, 'gui agent': 3, 'speech': 1, 'audio': 1, 'video generation': 2, 'image generation': 1,
    '3d': 1, 'gaussian': 1, 'medical': 1, 'biology': 1, 'protein': 1, 'math': 1,
    'state space': 2, 'mamba': 2, 'transformer': 1, 'attention': 1, 'sparse': 1, 'quantization': 1,
    'curriculum': 1, 'self-improvement': 3, 'self-play': 2, 'world action model': 3,
}
KW_RE = [(re.compile(r'(?<![a-z0-9])' + re.escape(k) + r'(?![a-z0-9])', re.I), w) for k, w in KW.items()]
AI_CATS = {'cs.AI', 'cs.CL', 'cs.LG', 'cs.CV', 'cs.RO', 'cs.MA', 'cs.SE', 'cs.IR', 'cs.NE', 'cs.SD', 'stat.ML', 'cs.HC', 'cs.CY', 'cs.CR', 'eess.AS', 'eess.IV', 'q-bio.NC', 'cs.DC', 'cs.PF', 'cs.GR', 'cs.PL', 'cs.DB', 'cs.OS', 'cs.NI', 'cs.DS', 'cs.LO', 'cs.SI'}


def score(text):
    s = 0
    for rx, w in KW_RE:
        if rx.search(text):
            s += w
    return s


def init_db(path=DB_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=60)
    con.execute('PRAGMA journal_mode=WAL')
    con.execute('''CREATE TABLE IF NOT EXISTS papers(
        arxiv_id TEXT PRIMARY KEY, version TEXT, title TEXT, abstract TEXT, authors TEXT,
        primary_cat TEXT, cats TEXT, published TEXT, updated TEXT, submitted_date TEXT,
        doi TEXT, journal_ref TEXT, comment TEXT, source_url TEXT,
        kw_score INTEGER DEFAULT 0, ai_relevant INTEGER DEFAULT 0, first_seen TEXT, last_seen TEXT)''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_papers_date ON papers(submitted_date)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_papers_cat ON papers(primary_cat)')
    con.execute('CREATE INDEX IF NOT EXISTS idx_papers_kw ON papers(kw_score)')
    con.execute('CREATE TABLE IF NOT EXISTS cites(arxiv_id TEXT PRIMARY KEY, cited_by_count INTEGER, fetched_at TEXT)')
    con.execute('CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)')
    con.commit()
    return con


def _get(url, timeout=120):
    last = None
    for a in range(RETRIES):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                if data[:2] == b'\x1f\x8b':
                    data = gzip.decompress(data)
                return data
        except Exception as e:
            last = e
            time.sleep(2.0 * (a + 1))
    raise last


def parse_entries(xml_bytes):
    """Parse Atom feed -> (total, [row dicts])"""
    out = []
    total = None
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return None, []
    A = '{http://www.w3.org/2005/Atom}'
    O = '{http://a9.com/-/spec/opensearch/1.1/}'
    for el in root.iter(A + 'totalResults'):
        try:
            total = int(el.text)
        except Exception:
            pass
    for el in root.iter(O + 'totalResults'):
        try:
            total = int(el.text)
        except Exception:
            pass
    AX = '{http://arxiv.org/schemas/atom}'
    for e in root.iter(A + 'entry'):
        raw_id = (e.findtext(A + 'id') or '').strip()
        m = re.search(r'/abs/([^v]+)(v\d+)?$', raw_id)
        if not m:
            continue
        aid = m.group(1)
        ver = m.group(2) or ''
        title = re.sub(r'\s+', ' ', (e.findtext(A + 'title') or '')).strip()
        summ = re.sub(r'\s+', ' ', (e.findtext(A + 'summary') or '')).strip()
        authors = [re.sub(r'\s+', ' ', (a.findtext(A + 'name') or '')).strip() for a in e.findall(A + 'author')]
        pub = (e.findtext(A + 'published') or '').strip()
        upd = (e.findtext(A + 'updated') or '').strip()
        cats = [c.get('term') for c in e.findall(A + 'category') if c.get('term')]
        prim = ''
        pc = e.find(AX + 'primary_category')
        if pc is not None:
            prim = pc.get('term') or ''
        if not prim and cats:
            prim = cats[0]
        doi = (e.findtext(AX + 'doi') or '').strip()
        jr = (e.findtext(AX + 'journal_ref') or '').strip()
        cm = re.sub(r'\s+', ' ', (e.findtext(AX + 'comment') or '')).strip()
        sdate = pub[:10] if pub else ''
        kw = score(title + ' ' + summ)
        ai_rel = 1 if (prim in AI_CATS or any(c in AI_CATS for c in cats) or kw >= 4) else 0
        out.append({
            'arxiv_id': aid, 'version': ver, 'title': title, 'abstract': summ, 'authors': json.dumps(authors, ensure_ascii=False),
            'primary_cat': prim, 'cats': json.dumps(cats), 'published': pub, 'updated': upd, 'submitted_date': sdate,
            'doi': doi, 'journal_ref': jr, 'comment': cm, 'source_url': 'https://arxiv.org/abs/%s' % aid,
            'kw_score': kw, 'ai_relevant': ai_rel, 'first_seen': dt.date.today().isoformat(), 'last_seen': dt.date.today().isoformat(),
        })
    return total, out


def upsert(con, rows):
    if not rows:
        return 0
    today = dt.date.today().isoformat()
    sql = '''INSERT INTO papers(arxiv_id,version,title,abstract,authors,primary_cat,cats,published,updated,submitted_date,doi,journal_ref,comment,source_url,kw_score,ai_relevant,first_seen,last_seen)
             VALUES(:arxiv_id,:version,:title,:abstract,:authors,:primary_cat,:cats,:published,:updated,:submitted_date,:doi,:journal_ref,:comment,:source_url,:kw_score,:ai_relevant,:first_seen,:last_seen)
             ON CONFLICT(arxiv_id) DO UPDATE SET version=excluded.version,title=excluded.title,abstract=excluded.abstract,authors=excluded.authors,
               primary_cat=excluded.primary_cat,cats=excluded.cats,published=excluded.published,updated=excluded.updated,submitted_date=excluded.submitted_date,
               doi=excluded.doi,journal_ref=excluded.journal_ref,comment=excluded.comment,kw_score=excluded.kw_score,ai_relevant=excluded.ai_relevant,last_seen=excluded.last_seen'''
    con.executemany(sql, rows)
    con.commit()
    return len(rows)


def fetch_query(q, cap=None, page=PAGE, verbose=True):
    """Fetch all pages of one search query up to cap (default DAY_CAP×?); returns rows."""
    allrows, seen, start = [], set(), 0
    total = None
    while True:
        url = API % (urllib.parse.quote(q, safe=':+[]TO'), start, page)
        try:
            data = _get(url)
        except Exception as e:
            print('  [err] %s start=%d %s: %s' % (q[:60], start, type(e).__name__, str(e)[:80]), flush=True)
            break
        tot, rows = parse_entries(data)
        if total is None and tot is not None:
            total = tot
        if not rows:
            break
        for r in rows:
            if r['arxiv_id'] in seen:
                continue
            seen.add(r['arxiv_id'])
            allrows.append(r)
        if verbose:
            print('    %s start=%d got=%d total=%s' % (q[:70], start, len(rows), total), flush=True)
        start += len(rows)
        if len(rows) < page or (cap and len(rows) >= cap) or (total is not None and start >= total) or start >= DAY_CAP:
            break
        time.sleep(SLEEP)
    return allrows, total


def harvest_day(con, date_str, verbose=True):
    """Harvest ALL papers with submittedDate == date_str (YYYY-MM-DD). Splits by 6h slices if >DAY_CAP."""
    d = date_str.replace('-', '')
    rows, seen = [], set()
    # 1) single-day query
    q = 'submittedDate:[%s0000+TO+%s2359]' % (d, d)
    got, total = fetch_query(q, verbose=verbose)
    for r in got:
        if r['arxiv_id'] not in seen:
            seen.add(r['arxiv_id']); rows.append(r)
    if total is not None and total > DAY_CAP or (total is not None and len(rows) < total and len(rows) >= DAY_CAP):
        if verbose:
            print('  day %s total=%s > cap (%d) -> splitting into 4x6h slices' % (date_str, total, DAY_CAP), flush=True)
        for h0 in (0, 6, 12, 18):
            qq = 'submittedDate:[%s%02d00+TO+%s%02d59]' % (d, h0, d, h0 + 5)
            g2, t2 = fetch_query(qq, verbose=verbose)
            for r in g2:
                if r['arxiv_id'] not in seen:
                    seen.add(r['arxiv_id']); rows.append(r)
            time.sleep(SLEEP)
    n = upsert(con, rows)
    con.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", ('day:' + date_str, json.dumps({'total_api': total, 'stored': len(rows), 'at': dt.datetime.now().isoformat(timespec='seconds')})))
    con.commit()
    if verbose:
        print('  day %s -> stored %d (api total %s)' % (date_str, len(rows), total), flush=True)
    return len(rows), total


def update_cites(con, days=30, verbose=True):
    """Refresh OpenAlex citation counts for arXiv papers of the last N days.

    OpenAlex cursor paging needs an API key now (401 "API key required for cursor paging"),
    so we use plain page= paging over a sorted query: cited_by_count:>1 fully (a few pages),
    plus the top-200 by citations among cited_by_count:>0.
    """
    src = 'S4306400194'  # OpenAlex source id for arXiv
    today = dt.date.today()
    frm = (today - dt.timedelta(days=days)).isoformat()
    to = today.isoformat()
    now = dt.datetime.now().isoformat(timespec='seconds')
    seen = set()
    for thr, maxpages in (('>1', 12), ('>0', 1)):
        page = 1
        while page <= maxpages:
            url = ('https://api.openalex.org/works?filter=primary_location.source.id:%s,from_publication_date:%s,to_publication_date:%s,cited_by_count:%s'
                   '&sort=cited_by_count:desc&per-page=200&page=%d&select=ids,title,cited_by_count,publication_date' % (src, frm, to, thr, page))
            try:
                data = json.loads(_get(url, timeout=60))
            except Exception as e:
                print('  [openalex err]', thr, page, type(e).__name__, str(e)[:100], flush=True)
                break
            res = data.get('results', [])
            if not res:
                break
            rows = []
            for w in res:
                ax = ((w.get('ids') or {}).get('arxiv') or '')
                m = re.search(r'abs/([^v/]+)', ax)
                if m and m.group(1) not in seen:
                    seen.add(m.group(1))
                    rows.append((m.group(1), int(w.get('cited_by_count') or 0), now))
            con.executemany("INSERT INTO cites(arxiv_id,cited_by_count,fetched_at) VALUES(?,?,?) ON CONFLICT(arxiv_id) DO UPDATE SET cited_by_count=excluded.cited_by_count,fetched_at=excluded.fetched_at", rows)
            con.commit()
            cnt = (data.get('meta') or {}).get('count', 0)
            if verbose:
                print('  cites thr%s page %d: +%d rows (total count %s)' % (thr, page, len(rows), cnt), flush=True)
            if page * 200 >= cnt:
                break
            page += 1
            time.sleep(0.25)
    return len(seen)


def stats(con):
    cur = con.cursor()
    print('DB:', DB_PATH, 'size %.1f MB' % (os.path.getsize(DB_PATH) / 1e6 if os.path.exists(DB_PATH) else 0))
    print('papers:', cur.execute('SELECT COUNT(*) FROM papers').fetchone()[0])
    print('by date (last 12):')
    for d, c in cur.execute('SELECT submitted_date, COUNT(*) FROM papers GROUP BY submitted_date ORDER BY submitted_date DESC LIMIT 12'):
        print('   %s  %5d' % (d, c))
    print('ai_relevant:', cur.execute('SELECT COUNT(*) FROM papers WHERE ai_relevant=1').fetchone()[0])
    print('cites rows:', cur.execute('SELECT COUNT(*) FROM cites').fetchone()[0])
    print('top primary cats:', cur.execute('SELECT primary_cat, COUNT(*) c FROM papers GROUP BY primary_cat ORDER BY c DESC LIMIT 10').fetchall())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='one submission date YYYY-MM-DD')
    ap.add_argument('--days', type=int, default=None, help='backfill last N days (yesterday backwards)')
    ap.add_argument('--since', default=None)
    ap.add_argument('--until', default=None)
    ap.add_argument('--update-cites', action='store_true')
    ap.add_argument('--cites-days', type=int, default=30)
    ap.add_argument('--stats', action='store_true')
    a = ap.parse_args()
    con = init_db()
    if a.stats:
        stats(con); return
    if a.update_cites:
        n = update_cites(con, a.cites_days)
        print('cites updated rows:', n); return
    dates = []
    if a.date:
        dates = [a.date]
    elif a.days:
        today = dt.date.today()
        dates = [(today - dt.timedelta(days=i)).isoformat() for i in range(a.days, 0, -1)]
    elif a.since and a.until:
        d0 = dt.date.fromisoformat(a.since); d1 = dt.date.fromisoformat(a.until)
        dates = [(d0 + dt.timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]
    if not dates:
        ap.print_help(); return
    t0 = time.time()
    tot = 0
    for d in dates:
        n, t = harvest_day(con, d)
        tot += n
    print('done %d days, stored/updated %d rows, %.1fs' % (len(dates), tot, time.time() - t0))
    stats(con)


if __name__ == '__main__':
    main()
