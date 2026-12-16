#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Translate the English-source items of a day's raw.json into Chinese, keyed by URL.

Why URL-keyed (2026-12-16 fix): render_daily.py used to look translations up by
"<source>#<index>" (zh.json). Whenever daily_brief.py is re-run the per-source item order
changes, so positional keys silently attach a translation to the wrong item (a reader
verification pass caught HF Papers / HN / Reuters titles paired with unrelated links).
This script writes reports/<date>/zh_by_url.json: {url: {title, summary, source, orig_title}},
and render_daily.py now prefers it (exact-title zh.get(title) stays as fallback).

Usage:
  python translate_items.py --date 2026-12-16 [--concurrency 16] [--limit 100]
Endpoint/model: local-only translate_local.json {"base": "...", "model": "..."} or env
  NEWS_TRANSLATE_BASE / NEWS_TRANSLATE_MODEL (OpenAI-compatible /chat/completions).
Read-only on the report dir; sends only the public news titles/snippets to the endpoint.
"""
import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPORTS = os.path.join(HERE, 'reports')
LOCAL_CFG = os.path.join(HERE, 'translate_local.json')

# English-language sources rendered in the fixed sections (the ones previously in zh.json)
EN_SOURCES = ['Hacker News', 'GitHub Trending', 'Lobsters', 'Dev.to', 'Product Hunt', 'arXiv',
              'HF Papers', 'TLDR AI', 'Import AI', 'BBC Top News', 'Reuters (Google News fallback)']

SYSTEM = ('你是中文科技新闻编辑。把给定的英文标题和摘要翻译成简体中文：'
          'title = 忠实、简洁的中文标题（不超过 30 字，保留专有名词/模型名/公司名原文，如 GPT-6.3、DeepSeek、NVIDIA）；'
          'summary = 一句中文摘要（不超过 60 字）。只输出 JSON：{"title": "...", "summary": "..."}。'
          '若摘要缺失或太短，按标题写一句不过度推断的说明。不要编造标题里没有的事实。')


def _cfg():
    c = {}
    if os.path.exists(LOCAL_CFG):
        try:
            c = json.load(open(LOCAL_CFG, encoding='utf-8'))
        except Exception:
            c = {}
    base = os.environ.get('NEWS_TRANSLATE_BASE') or c.get('base') or ''
    model = os.environ.get('NEWS_TRANSLATE_MODEL') or c.get('model') or 'deepseek-v4.1-flash-1214'
    key = os.environ.get('DS1214_API_KEY') or c.get('api_key') or ''
    ua = c.get('user_agent') or 'claude-cli/2.1.345 (external, cli)'
    return base.rstrip('/'), model, key, ua


def _chat(base, model, key, ua, prompt, max_tokens=400, timeout=120, retries=3):
    url = base + '/chat/completions'
    body = {'model': model, 'messages': [{'role': 'system', 'content': SYSTEM},
                                         {'role': 'user', 'content': prompt}],
            'max_tokens': max_tokens, 'temperature': 0.1}
    h = {'Content-Type': 'application/json', 'User-Agent': ua}
    if key:
        h['Authorization'] = 'Bearer ' + key
    data = json.dumps(body).encode('utf-8')
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=h, method='POST')
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read())
            txt = (((d.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            if txt:
                return txt
            last = RuntimeError('empty content')
        except Exception as e:
            last = e
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last)[:200])


def _parse_json(txt):
    """Extract the JSON object from the model output (tolerates code fences / leading prose / truncation)."""
    m = re.search(r'\{.*\}', txt, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            t = str(d.get('title') or '').strip()
            s = str(d.get('summary') or '').strip()
            if t:
                return t[:120], s[:200]
        except Exception:
            pass
    # lenient: pull "title": "..." / "summary": "..." even if the JSON was cut off
    mt = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)', txt)
    ms = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)', txt)
    t = bytes(mt.group(1), 'utf-8').decode('unicode_escape', 'ignore').strip() if mt else ''
    s = bytes(ms.group(1), 'utf-8').decode('unicode_escape', 'ignore').strip() if ms else ''
    if not t:
        raise ValueError('no title parsed: %r' % txt[:160])
    return t[:120], s[:200]


def translate_day(date_str, concurrency=16, limit=100, verbose=True):
    d = os.path.join(REPORTS, date_str)
    raw = json.load(open(os.path.join(d, 'raw.json'), encoding='utf-8'))
    base, model, key, ua = _cfg()
    if not base:
        raise SystemExit('no translate endpoint: set NEWS_TRANSLATE_BASE or translate_local.json base')
    out_path = os.path.join(d, 'zh_by_url.json')
    out = {}
    if os.path.exists(out_path):
        try:
            out = json.load(open(out_path, encoding='utf-8'))
        except Exception:
            out = {}
    todo = []
    for it in raw:
        if it.get('source') not in EN_SOURCES:
            continue
        u = (it.get('url') or '').strip()
        t = (it.get('title') or '').strip()
        if not u or not t:
            continue
        if u in out and out[u].get('orig_title') == t:
            continue
        todo.append(it)
    # cap per run (oldest cached first) so one run stays bounded
    todo = todo[:limit]
    if verbose:
        print('[translate] date=%s english_items=%d cached=%d todo=%d' % (
            date_str, sum(1 for x in raw if x.get('source') in EN_SOURCES), len(out), len(todo)))

    def job(it):
        t = it.get('title', '')
        sm = (it.get('summary') or '')[:500]
        prompt = 'source: %s\ntitle: %s\nsummary: %s' % (it.get('source', ''), t, sm or '(none)')
        txt = _chat(base, model, key, ua, prompt)
        zt, zs = _parse_json(txt)
        return it['url'].strip(), {'title': zt, 'summary': zs, 'source': it.get('source', ''), 'orig_title': t}

    ok = err = 0
    with cf.ThreadPoolExecutor(concurrency) as ex:
        futs = {ex.submit(job, it): it for it in todo}
        for f in cf.as_completed(futs):
            it = futs[f]
            try:
                u, rec = f.result()
                out[u] = rec
                ok += 1
            except Exception as e:
                err += 1
                sys.stderr.write('[translate] FAIL %s: %s\n' % ((it.get('title') or '')[:50], str(e)[:120]))
    json.dump(out, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    if verbose:
        print('[translate] ok=%d err=%d total_cached=%d -> %s' % (ok, err, len(out), out_path))
    return {'ok': ok, 'err': err, 'cached': len(out), 'todo': len(todo)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True)
    ap.add_argument('--concurrency', type=int, default=16)
    ap.add_argument('--limit', type=int, default=100)
    a = ap.parse_args()
    translate_day(a.date, concurrency=a.concurrency, limit=a.limit)
    return 0


if __name__ == '__main__':
    sys.exit(main())
