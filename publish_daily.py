#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Publish a day's briefing (daily.md + arxiv_report.md + status summary) into the public repo
Jason-fan20/news-daily under reports/<YYYY-MM-DD>/, and push.

The public repo is "maintained daily": every run of daily_brief.py / run_news_daily.sh calls
publish_daily.py (or you call it by hand) and the day's daily.md + arxiv_report.md land in
reports/<date>/ on GitHub. No database, no raw.json dumps (raw.json is ~300 KB/day), no history.

What is published per date:
  reports/<date>/daily.md         full Chinese briefing (all sections)
  reports/<date>/arxiv_report.md  arXiv full-corpus digest (if present)
  reports/<date>/summary.json     small stats (total, sources, radar, world, ai_radar, clusters)
  reports/<date>/meta.json        date, generated_at, sha256 of the files, counts of lines

Sanitizer: internal hostnames / local user paths / cluster ids in the published text are
replaced by generic wording; the publish aborts if any internal term still remains.
Idempotent: if reports/<date> in the repo already has identical content, nothing is committed.

Usage:
  python publish_daily.py --date 2026-12-16 [--dry-run] [--no-push] [--repo-dir path]
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, 'repo')
REPORTS = os.path.join(HERE, 'reports')

# Internal terms to scrub live in a LOCAL-ONLY config (news-daily/publish_internal.json, NOT in the repo):
#   {"internal": [[regex, replacement], ...], "forbidden": ["lowercase", ...]}
# If the file is missing (e.g. someone cloned only the public repo), sanitizing is a no-op and
# the forbidden scan is skipped.
_CFG = os.path.join(HERE, 'publish_internal.json')
INTERNAL = []
FORBIDDEN = []
if os.path.exists(_CFG):
    try:
        _c = json.load(open(_CFG, encoding='utf-8'))
        INTERNAL = [(re.compile(rx, re.I), rep) for rx, rep in _c.get('internal', [])]
        FORBIDDEN = [w.lower() for w in _c.get('forbidden', [])]
    except Exception as _e:
        sys.stderr.write('publish_internal.json parse error: %s\n' % _e)


def sanitize(text):
    for rx, rep in INTERNAL:
        text = rx.sub(rep, text)
    return text


def sha(s):
    return hashlib.sha256(s.encode('utf-8')).hexdigest()[:16]


def git(repo, *args, check=True):
    p = subprocess.run(['git', '-C', repo] + list(args), capture_output=True, text=True, encoding='utf-8', errors='replace')
    if check and p.returncode != 0:
        sys.stderr.write(p.stdout + p.stderr)
        raise SystemExit('git %s failed' % ' '.join(args))
    return (p.stdout + p.stderr).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='YYYY-MM-DD (default: today)')
    ap.add_argument('--repo-dir', default=REPO)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--no-push', action='store_true')
    ap.add_argument('--message', default=None)
    a = ap.parse_args()
    date = a.date or dt.date.today().strftime('%Y-%m-%d')
    src = os.path.join(REPORTS, date)
    if not os.path.isdir(src):
        print('no reports dir for %s' % date); return 1
    if not os.path.exists(os.path.join(a.repo_dir, '.git')):
        print('repo not initialised: %s' % a.repo_dir); return 2
    dst = os.path.join(a.repo_dir, 'reports', date)
    os.makedirs(dst, exist_ok=True)

    files = {}
    # 1) daily.md
    p = os.path.join(src, 'daily.md')
    if not os.path.exists(p):
        print('no daily.md in %s (run render_daily.py first)' % src); return 3
    daily = sanitize(open(p, encoding='utf-8').read())
    files['daily.md'] = daily
    # 2) arxiv_report.md (optional)
    p = os.path.join(src, 'arxiv_report.md')
    if os.path.exists(p):
        files['arxiv_report.md'] = sanitize(open(p, encoding='utf-8').read())
    # 3) summary.json from status.json (whitelist only, sanitized)
    p = os.path.join(src, 'status.json')
    if os.path.exists(p):
        try:
            st = json.load(open(p, encoding='utf-8'))
            keep = ['date', 'generated_at', 'elapsed_sec', 'total', 'per_source', 'missing_source_keys', 'radar_items',
                    'newsnow_platforms', 'newsnow_items', 'newsnow_failed', 'weighted_hits_top', 'x_watch_posts',
                    'world_items', 'world_trends', 'world_domains', 'ai_radar', 'ai_radar_errors', 'hot_clusters',
                    'top_clusters', 'arxiv', 'github_radar', 'github_radar_errors',
                    'gmail_news', 'gmail_news_errors']
            summ = {k: st[k] for k in keep if k in st}
            if isinstance(summ.get('gmail_news'), dict):
                summ['gmail_news'] = {k: v for k, v in summ['gmail_news'].items() if k != 'query'}
            files['summary.json'] = sanitize(json.dumps(summ, ensure_ascii=False, indent=1)) + '\n'
        except Exception as e:
            sys.stderr.write('summary.json skipped: %s\n' % e)

    changed = []
    for name, text in sorted(files.items()):
        tp = os.path.join(dst, name)
        cur = open(tp, encoding='utf-8').read() if os.path.exists(tp) else None
        if cur != text:
            if not a.dry_run:
                open(tp, 'w', encoding='utf-8', newline='\n').write(text)
            changed.append(name)
    mp = os.path.join(dst, 'meta.json')
    cur_meta = None
    if os.path.exists(mp):
        try:
            cur_meta = json.load(open(mp, encoding='utf-8'))
        except Exception:
            cur_meta = None
    files_meta = {n: {'bytes': len(t.encode('utf-8')), 'lines': t.count('\n'), 'sha256_16': sha(t)} for n, t in sorted(files.items())}
    if not changed and cur_meta and cur_meta.get('files') == files_meta:
        print('publish %s -> %s : unchanged, nothing to publish' % (date, dst))
        return 0
    meta = {
        'date': date, 'published_at': dt.datetime.now().isoformat(timespec='seconds'),
        'files': files_meta,
        'source': 'news-daily (scripts + daily.md)', 'license': 'MIT (scripts); news content belongs to original publishers',
    }
    metatxt = json.dumps(meta, ensure_ascii=False, indent=1) + '\n'
    cur = open(mp, encoding='utf-8').read() if os.path.exists(mp) else None
    if cur != metatxt:
        if not a.dry_run:
            open(mp, 'w', encoding='utf-8', newline='\n').write(metatxt)
        changed.append('meta.json')

    # forbidden-term scan over everything in reports/<date>
    bad = []
    for name in sorted(os.listdir(dst)):
        fp = os.path.join(dst, name)
        if not os.path.isfile(fp):
            continue
        txt = open(fp, encoding='utf-8', errors='ignore').read().lower()
        for w in FORBIDDEN:
            if w in txt:
                bad.append((name, w))
    if bad:
        sys.stderr.write('FORBIDDEN terms in published files (abort): %s\n' % bad[:20])
        return 4
    print('publish %s -> %s : changed=%s' % (date, dst, changed or '(nothing)'))
    if a.dry_run or not changed:
        return 0
    git(a.repo_dir, 'add', '-A', 'reports/' + date)
    st = git(a.repo_dir, 'status', '--porcelain', 'reports/' + date)
    if not st.strip():
        print('nothing to commit'); return 0
    msg = a.message or ('reports: %s daily briefing' % date)
    git(a.repo_dir, '-c', 'user.name=Jasonfan', '-c', 'user.email=Jasonfan@users.noreply.github.com', 'commit', '-q', '-m',
        msg + '\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>')
    print(git(a.repo_dir, 'log', '--oneline', '-1'))
    if not a.no_push:
        try:
            out = git(a.repo_dir, 'push', 'origin', 'HEAD:main')
            print(out[-400:] if out else 'pushed')
        except SystemExit as e:
            sys.stderr.write('push failed (commit kept locally): %s\n' % e)
            return 5
    return 0


if __name__ == '__main__':
    sys.exit(main())
