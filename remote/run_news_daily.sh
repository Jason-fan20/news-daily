#!/bin/bash
# news-daily aggregator launcher for Linux / macOS nodes
# Usage: bash run_news_daily.sh [--limit 10] [--render]
# Runs the same scripts as on Windows; data goes to ~/.local/share/news-daily/ (or $NEWS_DAILY_HOME).
set -u
BASE="${NEWS_DAILY_HOME:-$HOME/.local/share/news-daily}"
SKILL="$HOME/.claude/skills/news-aggregator-skill/scripts/fetch_news.py"
PY="${PYTHON:-python3}"
mkdir -p "$BASE/reports/$(date +%F)"
cd "$BASE" || exit 1
LIMIT=10
RENDER=0
while [ $# -gt 0 ]; do
  case "$1" in
    --limit) LIMIT="$2"; shift 2;;
    --render) RENDER=1; shift;;
    *) shift;;
  esac
done
# 1) base sources via the skill (expects bs4 + requests; skip gracefully if missing)
if [ -f "$SKILL" ]; then
  "$PY" "$SKILL" --source "hackernews,github,lobsters,devto,producthunt,infoq_cn,sspai,v2ex,ithome,qbitai,arxiv,huggingface,aihot,tldr_ai,import_ai,36kr,wallstreetcn,tencent,weibo,bbc_top,reuters,chinese_hotlists,zhihu_hot" --limit "$LIMIT" --no-save > reports/$(date +%F)/skill_raw.json 2> reports/$(date +%F)/fetch.err.log
fi
"$PY" - <<'PYEOF'
import json, os, datetime, collections
base = os.environ.get('NEWS_DAILY_HOME') or os.path.expanduser('~/.local/share/news-daily')
d = os.path.join(base, 'reports', datetime.date.today().strftime('%Y-%m-%d'))
os.makedirs(d, exist_ok=True)
items = []
p = os.path.join(d, 'skill_raw.json')
if os.path.exists(p):
    try:
        raw = json.load(open(p, encoding='utf-8'))
        items = raw if isinstance(raw, list) else raw.get('items', [])
    except Exception as e:
        print('skill raw parse error', e)
# newsnow hot lists (25 platforms, browser UA needed on cloud IPs)
try:
    import newsnow_hot
    nn, stats, weighted = newsnow_hot.fetch()
    titles = {x.get('title') for x in nn}
    items = [x for x in items if x.get('title') not in titles] + nn
    json.dump({'stats': stats, 'weighted_hits': weighted, 'items': nn}, open(os.path.join(d, 'newsnow.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('newsnow platforms ok=%d items=%d' % (sum(1 for v in stats.values() if v.get('n')), len(nn)))
except Exception as e:
    print('newsnow failed:', type(e).__name__, e)
# keyword radar + X watch
radar = []
try:
    import hot_radar
    radar = hot_radar.fetch_radar()
    json.dump(radar, open(os.path.join(d, 'radar.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('radar', len(radar))
except Exception as e:
    print('radar failed:', type(e).__name__, e)
try:
    import x_watch
    xr = x_watch.run()
    json.dump(xr, open(os.path.join(d, 'x_watch.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('x_watch posts=%d conv=%d errs=%s' % (len(xr['posts']), len(xr['conversations']), xr.get('errors')))
except Exception as e:
    print('x_watch failed:', type(e).__name__, e)
# AI research / GitHub / paper radar
try:
    import ai_radar
    ar = ai_radar.fetch_all()
    json.dump(ar, open(os.path.join(d, 'ai_radar.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('ai_radar', ar.get('stats'), 'errs', list(ar.get('errors', {}).keys()))
except Exception as e:
    print('ai_radar failed:', type(e).__name__, e)
# arXiv full-corpus DB increment (SQLite under ~/.local/share/news-daily/data/arxiv.db): yesterday + today so far, OpenAlex cites, digest
arxiv_stats = {}
try:
    import arxiv_harvest, arxiv_report, datetime as _dt
    _con = arxiv_harvest.init_db()
    _today = _dt.date.today()
    for _off in (1, 0):
        _ds = (_today - _dt.timedelta(days=_off)).isoformat()
        try:
            n = arxiv_harvest.harvest_day(_con, _ds)
            print('arxiv_harvest', _ds, 'stored', n)
        except Exception as _e:
            print('arxiv_harvest failed', _ds, type(_e).__name__, _e)
    try:
        arxiv_harvest.update_cites(_con, 30, verbose=False)
    except Exception as _e:
        print('arxiv cites failed', type(_e).__name__, _e)
    _info = arxiv_report.build(_con, days=30, top=25)
    open(os.path.join(d, 'arxiv_report.md'), 'w', encoding='utf-8').write(arxiv_report.render(_info))
    json.dump(_info, open(os.path.join(d, 'arxiv_topics.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    arxiv_stats = {'total': _info.get('total'), 'last24h': _info.get('last24h_n'), 'cites': _info.get('cites_available')}
    print('arxiv_report ok', arxiv_stats)
except Exception as e:
    print('arxiv failed:', type(e).__name__, e)
# GitHub all-languages radar (trending all/per-language/weekly/spoken + new repos 1d/7d/30d + updates + releases)
ghr_stats = {}
try:
    import github_radar
    gh = github_radar.fetch_all()
    json.dump(gh, open(os.path.join(d, 'github_radar.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    open(os.path.join(d, 'github_radar.md'), 'w', encoding='utf-8').write(github_radar.render_gh(gh))
    ghr_stats = gh.get('stats', {})
    print('github_radar', ghr_stats, 'errs', list(gh.get('errors', {}).keys()))
except Exception as e:
    print('github_radar failed:', type(e).__name__, e)
# Gmail read-only newsletter radar (allowlisted senders only; GET only, never sends; needs ~/.gmail-mcp OAuth files — skipped cleanly if absent)
gmail_stats = {}
try:
    import gmail_news
    gmres = gmail_news.fetch_all()
    json.dump(gmres, open(os.path.join(d, 'gmail_news.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    open(os.path.join(d, 'gmail_news.md'), 'w', encoding='utf-8').write(gmail_news.render(gmres))
    gmail_stats = gmres.get('stats', {})
    print('gmail_news', gmail_stats, 'errs', list(gmres.get('errors', {}).keys()))
except Exception as e:
    print('gmail_news failed:', type(e).__name__, e)
# all-domain world radar (Google News topics x locales + intl outlets + Google Trends)
try:
    import world_radar
    w = world_radar.fetch_all()
    json.dump(w, open(os.path.join(d, 'world.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('world items=%d trends=%d errs=%d domains=%s' % (len(w['items']), len(w['trends']), len(w['errors']), w['domains']))
except Exception as e:
    print('world failed:', type(e).__name__, e)
json.dump(items, open(os.path.join(d, 'raw.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
try:
    import cluster
    cl = cluster.build_clusters(items, radar)
    json.dump(cl, open(os.path.join(d, 'hot_clusters.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('clusters', len(cl), [c['label'] for c in cl[:6]])
except Exception as e:
    print('cluster failed:', type(e).__name__, e)
json.dump({'date': os.path.basename(d), 'total': len(items), 'per_source': dict(collections.Counter(x.get('source', '?') for x in items)), 'radar_items': len(radar),
           'world_items': len(w['items']) if 'w' in globals() else 0, 'world_trends': len(w['trends']) if 'w' in globals() else 0,
           'world_domains': w.get('domains') if 'w' in globals() else {}, 'world_errors': len(w.get('errors', {})) if 'w' in globals() else 0,
           'ai_radar': ar.get('stats', {}) if 'ar' in globals() else {},
           'ai_radar_errors': list(ar.get('errors', {}).keys()) if 'ar' in globals() else [],
           'arxiv': arxiv_stats if 'arxiv_stats' in globals() else {},
           'github_radar': ghr_stats if 'ghr_stats' in globals() else {},
           'gmail_news': gmail_stats if 'gmail_stats' in globals() else {},
           'hot_clusters': len(cl) if 'cl' in globals() else 0}, open(os.path.join(d, 'status.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print('date=%s total=%d' % (os.path.basename(d), len(items)))
PYEOF
if [ "$RENDER" = 1 ]; then "$PY" render_daily.py || true; fi
# publish the day's briefing to the public repo (if this node has the repo clone)
if [ -d "$BASE/repo/.git" ] && [ -f "$BASE/publish_daily.py" ]; then "$PY" "$BASE/publish_daily.py" --date "$(date +%F)" || true; fi
