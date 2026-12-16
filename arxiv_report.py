#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Turn the arXiv SQLite DB (written by arxiv_harvest.py) into "effective information":

  1. daily counts by primary category (last N days) + AI-relevant share
  2. keyword-topic pulses: for each tracked topic (agent / world model / embodied / reasoning / RL /
     diffusion / efficiency / safety / interpretability / multimodal / eval-benchmark / graph ...)
     counts in the last 24h vs the previous 7-day daily average → "up/flat/down" + top papers
  3. top AI-relevant papers in the window (kw_score, then OpenAlex citations if present)
  4. most-cited arXiv papers of the window (OpenAlex cites table)
  5. new-to-db titles (first_seen = today) → for daily digest use

Usage:
  python3 arxiv_report.py --days 30 --top 25              # full markdown to stdout
  python3 arxiv_report.py --out reports/<date>/arxiv_report.md
  python3 arxiv_report.py --topics-out reports/<date>/arxiv_topics.json
"""
import argparse
import collections
import datetime as dt
import json
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, 'data', 'arxiv.db')

TOPICS = [
    ('agent', r'(?<![a-z])agents?(?![a-z])|agentic|multi-agent|tool use|coding agent|gui agent|computer use|self-improvement'),
    ('world-model', r'world model|world models|world action model|jepa|video world model|predictive world'),
    ('embodied-robotics', r'embodied|robot|robotics|vla|vision-language-action|humanoid|manipulation|locomotion'),
    ('reasoning', r'reasoning|chain-of-thought|test-time|verifiable reward|math reasoning|theorem prov'),
    ('rl', r'reinforcement learning|\brl\b|\brlhf\b|\bppo\b|\bgrpo\b|policy optimization'),
    ('llm-arch', r'mixture of experts|\bmoe\b|state space|mamba|linear attention|long context|kv cache|sparse attention'),
    ('diffusion-gen', r'diffusion|flow matching|image generation|video generation|text-to-image|text-to-video|autoregressive image'),
    ('multimodal', r'multimodal|vision-language|\bvlm\b|\blvlm\b|audio-language|omni-modal'),
    ('efficiency', r'quantization|distillation|pruning|inference efficiency|speculative decoding|\bkernel\b|\bgpu\b|compression'),
    ('safety-align', r'alignment|\bsafety\b|jailbreak|red team|harmful|guardrail'),
    ('interpretability', r'interpretability|mechanistic|circuit|probing|representation learning|sparse autoencoder'),
    ('eval-benchmark', r'benchmark|evaluation suite|\bleaderboard\b|test set|evaluation of'),
    ('retrieval-rag', r'retrieval-augmented|\brag\b|retrieval|vector database|embedding'),
    ('scientific-ai', r'protein|molecul|drug discovery|materials|climate|weather forecasting|biology|physics-informed'),
]
TOPIC_RE = [(n, re.compile(p, re.I)) for n, p in TOPICS]


def connect(path=DB_PATH):
    if not os.path.exists(path):
        raise SystemExit('no DB at %s (run arxiv_harvest.py on the data node first)' % path)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def topic_counts(con, d0, d1):
    out = collections.defaultdict(int)
    rows = con.execute('SELECT title, abstract FROM papers WHERE submitted_date BETWEEN ? AND ?', (d0, d1)).fetchall()
    for r in rows:
        text = (r['title'] or '') + ' ' + (r['abstract'] or '')
        for n, rx in TOPIC_RE:
            if rx.search(text):
                out[n] += 1
    return out, len(rows)


def build(con, today=None, days=30, top=20):
    if not isinstance(con.row_factory, type) and con.row_factory is None:
        con.row_factory = sqlite3.Row
    today = today or dt.date.today()
    # anchor = latest day present in DB (today's submissions are still incomplete during the day)
    _mx = con.execute('SELECT MAX(submitted_date) FROM papers').fetchone()[0]
    anchor = dt.date.fromisoformat(_mx) if _mx else today
    d1 = max(anchor, today).isoformat() if _mx and anchor > today else anchor.isoformat()
    d0 = (anchor - dt.timedelta(days=days)).isoformat()
    y0 = anchor.isoformat()
    prev7 = [((anchor - dt.timedelta(days=i)).isoformat()) for i in range(1, 8)]
    info = {'generated_at': dt.datetime.now().isoformat(timespec='seconds'), 'days': days, 'window': [d0, d1], 'anchor': anchor.isoformat()}
    # 1) daily counts
    daily = con.execute('SELECT submitted_date, COUNT(*) n, SUM(ai_relevant) ai FROM papers WHERE submitted_date BETWEEN ? AND ? GROUP BY submitted_date ORDER BY submitted_date', (d0, d1)).fetchall()
    info['daily'] = [{'date': r['submitted_date'], 'n': r['n'], 'ai': r['ai'] or 0} for r in daily]
    info['total'] = sum(x['n'] for x in info['daily'])
    # 2) topic pulses: last day vs previous 7-day daily mean
    cur, cur_n = topic_counts(con, y0, d1)
    prev, prev_n = topic_counts(con, min(prev7), max(prev7))
    prev_day_avg = prev_n / 7.0 if prev_n else 0
    topics = []
    for name, _ in TOPIC_RE:
        c = cur.get(name, 0)
        p = prev.get(name, 0) / 7.0
        ratio = (c / p) if p > 0 else None
        topics.append({'topic': name, 'last24h': c, 'prev7_avg': round(p, 1), 'ratio': round(ratio, 2) if ratio is not None else None,
                       'share_last24h': round(c / cur_n, 3) if cur_n else 0})
    topics.sort(key=lambda x: -x['last24h'])
    info['topics'] = topics
    info['last24h_n'] = cur_n
    info['prev7_n'] = prev_n
    # 3) top AI-relevant last 3 days by kw_score + citations
    d3 = (anchor - dt.timedelta(days=2)).isoformat()
    rows = con.execute('''SELECT p.arxiv_id,p.title,p.primary_cat,p.cats,p.submitted_date,p.kw_score,p.ai_relevant,p.source_url,p.authors,
                                 COALESCE(c.cited_by_count,0) cites
                          FROM papers p LEFT JOIN cites c ON c.arxiv_id=p.arxiv_id
                          WHERE p.submitted_date BETWEEN ? AND ? AND p.ai_relevant=1
                          ORDER BY p.kw_score DESC, cites DESC LIMIT ?''', (d3, d1, top * 3)).fetchall()
    info['top_ai'] = [dict(r) for r in rows[:top]]
    # 4) most-cited in window (OpenAlex)
    cited = con.execute('''SELECT p.arxiv_id,p.title,p.primary_cat,p.submitted_date,p.kw_score,c.cited_by_count,p.source_url
                           FROM cites c JOIN papers p ON p.arxiv_id=c.arxiv_id
                           WHERE c.cited_by_count>0 AND p.submitted_date BETWEEN ? AND ?
                           ORDER BY c.cited_by_count DESC LIMIT ?''', (d0, d1, top)).fetchall()
    info['most_cited'] = [dict(r) for r in cited]
    info['cites_available'] = con.execute('SELECT COUNT(*) FROM cites').fetchone()[0]
    # 5) top per primary category (AI cats) for last 3 days
    percat = {}
    for r in rows:
        percat.setdefault(r['primary_cat'], []).append(r)
    info['per_cat_top'] = {k: [dict(x) for x in v[:5]] for k, v in percat.items()}
    return info


def render(info):
    L = []
    L.append('## 📚 arXiv 全量库（%s）' % info['generated_at'][:16])
    L.append('')
    L.append('> 数据源：arXiv API 按提交日全分类抓取（%s → %s，共 %d 篇，其中 AI 相关 %d 篇）；引用数来自 OpenAlex（库内 cites 行 %d）。' % (
        info['window'][0], info['window'][1], info['total'], sum(x['ai'] for x in info['daily']), info.get('cites_available', 0)))
    L.append('')
    L.append('### 每日提交量（近期）')
    for x in info['daily'][-10:]:
        L.append('- %s：%d 篇（AI 相关 %d）' % (x['date'], x['n'], x['ai']))
    L.append('')
    L.append('### 主题脉搏（最新提交日 %s vs 前 7 天日均）' % info.get('anchor', ''))
    L.append('| 主题 | 24h | 前7日均 | 比 | 占比 |')
    L.append('|---|---|---|---|---|')
    for t in info['topics']:
        L.append('| %s | %d | %.1f | %s | %.0f%% |' % (t['topic'], t['last24h'], t['prev7_avg'], ('%.1f×' % t['ratio']) if t['ratio'] is not None else '-', 100 * t['share_last24h']))
    L.append('')
    L.append('### 最近 3 天 AI 相关高信号论文（kw_score 排序）')
    for p in info['top_ai'][:20]:
        L.append('- [%s](%s) — %s · %s · kw=%s%s' % (p['title'][:110], p['source_url'], p['primary_cat'], p['submitted_date'], p['kw_score'],
                                                 (' · 引用 %s' % p['cites']) if p.get('cites') else ''))
    L.append('')
    if info.get('most_cited'):
        L.append('### 窗口内被引最高 arXiv 论文（OpenAlex）')
        for p in info['most_cited'][:15]:
            L.append('- [%s](%s) — 引用 %s · %s · %s' % (p['title'][:110], p['source_url'], p['cited_by_count'], p['primary_cat'], p['submitted_date']))
        L.append('')
    return '\n'.join(L) + '\n'


def main():
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=30)
    ap.add_argument('--top', type=int, default=20)
    ap.add_argument('--db', default=DB_PATH)
    ap.add_argument('--out', default=None)
    ap.add_argument('--topics-out', default=None)
    a = ap.parse_args()
    con = connect(a.db)
    info = build(con, days=a.days, top=a.top)
    md = render(info)
    if a.out:
        open(a.out, 'w', encoding='utf-8').write(md)
        print('wrote', a.out)
    else:
        print(md)
    if a.topics_out:
        json.dump(info, open(a.topics_out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print('wrote', a.topics_out)


if __name__ == '__main__':
    main()
