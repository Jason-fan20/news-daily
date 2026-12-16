#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Cross-source story clustering ("hot radar") for the daily news briefing.

Input : reports/<date>/raw.json (fixed-source items) + reports/<date>/radar.json (keyword radar items)
Output: reports/<date>/hot_clusters.json  + a markdown block returned by render_clusters()

How it works (no ML, deterministic, inspectable):
  1. Each item's title+summary is scanned for signal terms:
       - topic match keywords from topics.json (e.g. "JEPA", "杨立昆", "GPT-", "DeepSeek")
       - salient Latin tokens (>=3 chars, not stopwords) e.g. "jepa", "lyria", "skydive", "deepseek"
       - CJK terms from topic match lists (no generic segmentation -> no garbage)
  2. Items sharing a term are grouped; each cluster is scored by
       distinct publishers * 2 + distinct fixed sources + log10(heat+1)
     and only clusters with >= MIN_PUBLISHERS distinct publishers are reported as "hot".
  3. Clusters are merged by overlapping term sets (union-find) so e.g. "jepa" + "lecun" +
     "孙俊涵" become ONE story cluster instead of three.
"""
import collections
import json
import math
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))

MIN_PUBLISHERS = 2

STOP = set("""
the a an and or of to in on for with by from at as is are was were be been being this that these those
it its his her their our your my we you they he she them us i not no but if then than so such can could
will would should may might must do does did done have has had having about into over after before
more most less least new news report reports says said say update updates live video watch how what
why who when where which top best first last year years day days week month today now vs via amid
ai's s t d ll re ve m
""".split())

LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9\.\-]{2,}")
CJK_RE = re.compile(r"[一-鿿]{2,}")


def _load_topics():
    p = os.path.join(HERE, 'topics.json')
    try:
        return json.load(open(p, encoding='utf-8')).get('topics', [])
    except Exception:
        return []


def _publisher(it):
    if it.get('publisher'):
        return str(it['publisher'])
    src = it.get('source', '')
    # fixed sources: use the source name itself as the publisher identity
    return src


def _norm_term(t):
    return t.lower().strip('.-')


GENERIC_LATIN = set("""
news global world report says update live video watch today week year time times data free new best top
first last more most less release releases launches launch shipment shipments ship market stock stocks
company companies people users user study research science tech technology business economy growth
growth rate yuan dollar billion million percent rise drop cut plan plans deal law court police
says said report reports according official officials government minister president trump china
chinese us uk eu india russia ukraine war peace g20 summit meeting talks visit state
""".split())


def _clean_title(t):
    """Drop the ' - Publisher' suffix Google News appends (so the publisher name does not match entities)."""
    t = (t or '').strip()
    return re.sub(r'\s+-\s+[^-]{2,40}$', '', t)


def _entity_re(kw):
    k = kw.lower()
    if re.search(r'[一-鿿]', k):
        return None
    # latin entity: word-boundary-ish match, hyphen/dot allowed inside (gpt-6.3, claude code)
    return re.compile(r'(?<![a-z0-9])' + re.escape(k) + r'(?![a-z0-9])')


_ENTITY_RES = {}
def _has_entity(low, kw):
    if kw not in _ENTITY_RES:
        _ENTITY_RES[kw] = _entity_re(kw)
    rx = _ENTITY_RES[kw]
    if rx is None:
        return kw.lower() in low
    return bool(rx.search(low))


def extract_terms(it, entities):
    """Return the entity terms of an item (from topics.json 'entities', distinctive entity-like)."""
    # entity matching on the TITLE only: summaries of round-up posts ("派早报", GitHub descriptions,
    # 'mentioning' newsletters) list many entities and would glue unrelated topics together.
    title = _clean_title(it.get('title'))
    low = title.lower()
    terms = set()
    for kw in entities:
        if _has_entity(low, kw):
            terms.add('e:' + kw.lower())
    return terms


def general_terms(it, filter_kws):
    """Latin tokens (>=4 chars, not stopwords) not already covered by a topic filter keyword."""
    text = (it.get('title') or '') + ' ' + (it.get('summary') or '')
    fk = [k.lower() for k in filter_kws]
    out = set()
    for m in LATIN_RE.findall(text):
        t = _norm_term(m)
        if len(t) < 4 or t in STOP or t in GENERIC_LATIN or t.isdigit():
            continue
        if any(t == k or t.startswith(k + '-') or t.endswith('-' + k) or (k in t and len(k) >= 5) for k in fk):
            continue
        out.add('g:' + t)
    return out


MIN_GENERIC_PUBLISHERS = 4
MAX_GENERIC_TERMS = 0   # 0 = disabled; generic terms are too noisy (agent/robot/chip) -> entity-only clustering


def build_clusters(raw, radar, topics=None):
    topics = topics or _load_topics()
    filter_kws = []
    entities = []
    for tp in topics:
        filter_kws.extend(tp.get('match', []))
        entities.extend(tp.get('entities', []))
    filter_kws = list(dict.fromkeys(filter_kws))
    entities = list(dict.fromkeys(entities))

    items = list(raw) + list(radar)
    term_to_items = collections.defaultdict(list)
    for it in items:
        for t in extract_terms(it, entities):
            term_to_items[t].append(it)
        if MAX_GENERIC_TERMS:
            gt = general_terms(it, filter_kws)
            if gt:
                for t in gt:
                    term_to_items[t].append(it)

    # keep terms with >= MIN_PUBLISHERS distinct publishers (entity terms); generic terms need more
    strong = {}
    for t, arr in term_to_items.items():
        pubs = {_publisher(x) for x in arr}
        need = MIN_PUBLISHERS if t.startswith('e:') else max(MIN_PUBLISHERS, MIN_GENERIC_PUBLISHERS)
        if len(pubs) >= need:
            strong[t] = arr

    # merge terms into one story only when their item sets overlap strongly (Jaccard >= JACCARD_MERGE).
    # A single article mentioning both "gemini" and "gpt" must NOT glue the two topics together.
    JACCARD_MERGE = 0.5
    parents = {t: t for t in strong}

    def find(a):
        while parents[a] != a:
            parents[a] = parents[parents[a]]
            a = parents[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parents[ra] = rb

    tset = {t: {id(x) for x in arr} for t, arr in strong.items()}
    tl = list(strong.keys())
    for i in range(len(tl)):
        for j in range(i + 1, len(tl)):
            A, B = tset[tl[i]], tset[tl[j]]
            if not A or not B:
                continue
            inter = len(A & B)
            jac = inter / float(len(A | B))
            if jac >= JACCARD_MERGE:
                union(tl[i], tl[j])

    groups = collections.defaultdict(list)
    for t in strong:
        groups[find(t)].append(t)

    clusters = []
    for root, terms in groups.items():
        arr = []
        seen = set()
        for t in terms:
            for it in strong[t]:
                k = id(it)
                if k in seen:
                    continue
                seen.add(k)
                arr.append(it)
        pubs = {_publisher(x) for x in arr}
        sources = {x.get('source', '') for x in arr}
        heat = 0.0
        for x in arr:
            for num in re.findall(r'([\d,]+)', str(x.get('heat', ''))):
                try:
                    heat = max(heat, float(num.replace(',', '')))
                except Exception:
                    pass
        score = len(pubs) * 2 + len(sources) + (math.log10(heat + 1) if heat else 0)
        term_pub = sorted(terms, key=lambda t: -len({_publisher(x) for x in strong[t]}))
        top_terms = [t.split(':', 1)[1] for t in term_pub[:6]]
        # label = the single most-mentioned entity (tie-break: longer/more specific name)
        lead = sorted(term_pub, key=lambda t: (-len({_publisher(x) for x in strong[t]}), -len(t)))[0]
        clusters.append({
            'label': lead.split(':', 1)[1],
            'terms': top_terms,
            'n_publishers': len(pubs),
            'n_sources': len(sources),
            'n_items': len(arr),
            'publishers': sorted(pubs)[:20],
            'sources': sorted(sources),
            'score': round(score, 2),
            'titles': [{'title': x.get('title'), 'url': x.get('url'), 'publisher': _publisher(x),
                        'source': x.get('source'), 'time': x.get('time', ''), 'trend': x.get('trend', ''),
                        'rank': x.get('rank')} for x in arr[:12]],
        })
    clusters.sort(key=lambda c: (-c['score'], -c['n_publishers']))
    return clusters


def _short_pub(x):
    pub = x.get('publisher') or x.get('source') or ''
    return pub[:22]


def render_clusters(clusters, top_n=10):
    lines = ['## 🔥 今日热点雷达（跨源聚类）', '',
             '> 同一事件被 ≥%d 个不同发布方提到才上榜；按 发布方数 × 2 + 来源数 + log10(热度) 打分。' % MIN_PUBLISHERS, '']
    shown = 0
    for c in clusters:
        if shown >= top_n:
            break
        items = [x for x in c['titles'] if x.get('title')]
        if not items:
            continue
        shown += 1
        # one-line summary: which publishers are talking about it
        pubs_line = '、'.join(dict.fromkeys(_short_pub(x) for x in items))[:140]
        lines.append('### %d. %s — %d 个发布方 · %d 条' % (shown, c['label'][:80], c['n_publishers'], c['n_items']))
        lines.append('发布方：%s' % pubs_line)
        for x in items[:5]:
            title = _clean_title(x['title'] or '')[:110]
            tr = {'up': ' ↑', 'down': ' ↓', 'new': ' 🆕'}.get(x.get('trend', ''), '')
            lines.append('- [%s](%s) — %s%s' % (title, x.get('url', ''), _short_pub(x), tr))
        lines.append('')
    if shown == 0:
        lines.append('（今日没有跨源聚类达到阈值）')
        lines.append('')
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    import sys
    import datetime
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    date = sys.argv[1] if len(sys.argv) > 1 else datetime.date.today().strftime('%Y-%m-%d')
    d = os.path.join(HERE, 'reports', date)
    raw = json.load(open(os.path.join(d, 'raw.json'), encoding='utf-8'))
    rp = os.path.join(d, 'radar.json')
    radar = json.load(open(rp, encoding='utf-8')) if os.path.exists(rp) else []
    cl = build_clusters(raw, radar)
    json.dump(cl, open(os.path.join(d, 'hot_clusters.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('clusters', len(cl))
    for c in cl[:8]:
        print(' -', c['score'], '| pubs', c['n_publishers'], '|', c['label'][:70])
