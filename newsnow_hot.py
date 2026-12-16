#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Multi-platform hot lists via the NewsNow public API (borrowed from TrendRadar / NewsNow).

Source of the approach:
  - sansan0/TrendRadar (64k★): default API `https://newsnow.busiyi.world/api/s?id=<id>&latest`,
    platform id list in `config/config.yaml`; frequency-word weighting + rank-trend helpers.
  - ourongxing/newsnow (22k★): `shared/sources.json` (66 source ids).
The public instance is read-only and unauthenticated.

What we borrow:
  1. One request per platform -> `items` already ordered by rank (index 0 = rank 1).
     We map them to the same item shape the rest of news-daily uses:
        {source: '<中文名>', title, url, time, heat: '<rank>/<n>', rank, publisher: '<中文名>',
         summary: '热榜第N名', source_id: '<newsnow id>', source_group: '热榜聚合'}
     URL rules copied from TrendRadar's url-filler: prefer `url`, else `mobileUrl`, else `https://news.now.com/home/hot`?
     (we fall back to the platform home page).
  2. Rank history: every run appends today's `{platform: {title: rank}}` to history/<date>.json and
     compares with the previous snapshot (history/prev.json) so the renderer can show ↑/↓/NEW
     (same idea as TrendRadar `calculate_rank_trend`: smaller rank = up, absent before = new).
  3. TrendRadar-style weighted hit list (`weighted_hits`): match topics.json `match` regex-ish keywords
     against hot-list titles, weight = rank(0.6) + frequency(0.3) + hotness(0.1), exactly:
        rank_score = mean(11 - min(rank,10)) * 10
        frequency  = min(count, 10) * 10          (count = platforms carrying a matching title)
        hotness    = (count of mentions ranked <= 5) / count * 100
        total = 0.6*rank + 0.3*frequency + 0.1*hotness
Only platforms we do NOT already fetch through the skill's own sources are enabled by default to avoid
duplicating 微博/知乎/百度/头条/B站/贴吧/澎湃/华尔街见闻/IT之家.
"""
import collections
import datetime
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import concurrent.futures as cf

HERE = os.path.dirname(os.path.abspath(__file__))
API = 'https://newsnow.busiyi.world/api/s?id=%s&latest'
HIST = os.path.join(HERE, 'history')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36'

# (newsnow id, 中文名, 分区, 默认启用, 主页 fallback)
# 已由 fetch_news.py 自带源覆盖的: weibo zhihu baidu toutiao bilibili-hot-search tieba thepaper
# wallstreetcn-hot ithome 36kr hacker-news github-trending-today(producthunt-like) -> 默认关闭避免重复
PLATFORMS = [
    ('douyin', '抖音热榜', '消费热榜', True, 'https://www.douyin.com/hot'),
    ('cls-hot', '财联社热门', '国内财经', True, 'https://www.cls.cn/'),
    ('cls-telegraph', '财联社电报', '国内财经', True, 'https://www.cls.cn/telegraph'),
    ('jin10', '金十数据', '国内财经', True, 'https://www.jin10.com/'),
    ('xueqiu-hotstock', '雪球热股', '国内财经', True, 'https://xueqiu.com/'),
    ('ifeng', '凤凰网', '国际', True, 'https://www.ifeng.com/'),
    ('cankaoxiaoxi', '参考消息', '国际', True, 'http://www.cankaoxiaoxi.com/'),
    ('zaobao', '联合早报', '国际', True, 'https://www.zaobao.com/'),
    ('douban', '豆瓣', '消费热榜', True, 'https://www.douban.com/'),
    ('hupu', '虎扑', '消费热榜', True, 'https://bbs.hupu.com/'),
    ('juejin', '掘金', '科技开源', True, 'https://juejin.cn/'),
    ('solidot', 'Solidot', '科技开源', True, 'https://www.solidot.org/'),
    ('tencent-hot', '腾讯新闻热榜', '国内财经', True, 'https://news.qq.com/'),
    ('coolapk', '酷安', '科技开源', True, 'https://www.coolapk.com/'),
    ('nowcoder', '牛客', '科技开源', True, 'https://www.nowcoder.com/'),
    ('freebuf', 'FreeBuf', '科技开源', True, 'https://www.freebuf.com/'),
    ('gelonghui', '格隆汇', '国内财经', True, 'https://www.gelonghui.com/'),
    ('fastbull-news', 'FastBull', '国际', True, 'https://www.fastbull.com/'),
    ('kaopu', '靠谱新闻', '国际', True, 'https://kaopu.news/'),
    ('pcbeta', '远景论坛', '科技开源', True, 'https://bbs.pcbeta.com/'),
    ('chongbuluo-hot', '虫部落', '科技开源', True, 'https://www.chongbuluo.com/'),
    ('dongqiudi', '懂球帝', '消费热榜', True, 'https://www.dongqiudi.com/'),
    ('steam', 'Steam', '消费热榜', True, 'https://store.steampowered.com/'),
    ('iqiyi-hot-ranklist', '爱奇艺热播', '消费热榜', True, 'https://www.iqiyi.com/'),
    ('mktnews-flash', 'MKTNews', '国际', True, 'https://www.mktnews.net/'),
    ('sputniknewscn', '卫星通讯社', '国际', False, 'https://sputniknews.cn/'),
    # duplicates of skill-native sources, kept here only for the weighted aggregation if enabled
    ('weibo', '微博', '消费热榜', False, 'https://s.weibo.com/'),
    ('zhihu', '知乎', '消费热榜', False, 'https://www.zhihu.com/'),
    ('baidu', '百度热搜', '消费热榜', False, 'https://top.baidu.com/'),
    ('toutiao', '今日头条', '消费热榜', False, 'https://www.toutiao.com/'),
    ('bilibili-hot-search', 'B站热搜', '消费热榜', False, 'https://www.bilibili.com/'),
    ('tieba', '贴吧', '消费热榜', False, 'https://tieba.baidu.com/'),
    ('thepaper', '澎湃新闻', '国内财经', False, 'https://www.thepaper.cn/'),
    ('wallstreetcn-hot', '华尔街见闻', '国内财经', False, 'https://wallstreetcn.com/'),
    ('hacker-news', 'Hacker News', '科技开源', False, 'https://news.ycombinator.com/'),
    ('github-trending-today', 'GitHub Trending', '科技开源', False, 'https://github.com/trending'),
]
DEFAULT_IDS = [p[0] for p in PLATFORMS if p[3]]
META = {p[0]: p for p in PLATFORMS}


def _fetch_one(pid, limit=20, timeout=15):
    url = API % urllib.parse.quote(pid)
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode('utf-8'))
    return d


def fetch_platforms(ids=None, limit=20, workers=12, timeout=15):
    """Return (items, stats). items ordered per platform by rank."""
    ids = list(ids or DEFAULT_IDS)
    items, stats = [], {}
    def work(pid):
        try:
            return pid, _fetch_one(pid, limit, timeout)
        except Exception as e:
            return pid, {'_err': '%s: %s' % (type(e).__name__, e)}
    with cf.ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(work, ids))
    today = datetime.date.today().strftime('%Y-%m-%d')
    for pid, d in res:
        name = META.get(pid, (pid, pid, '其他', True, ''))[1]
        home = META.get(pid, (pid, pid, '其他', True, ''))[4]
        if '_err' in d or not isinstance(d, dict):
            stats[pid] = {'name': name, 'n': 0, 'err': d.get('_err', 'bad') if isinstance(d, dict) else 'bad'}
            continue
        raw = [x for x in (d.get('items') or []) if x.get('title')]
        raw = raw[:limit]
        n = len(raw)
        for i, x in enumerate(raw):
            rank = i + 1
            url = x.get('url') or x.get('mobileUrl') or home
            items.append({
                'source': name, 'publisher': name,
                'title': ' '.join(str(x.get('title', '')).split()),
                'url': url,
                'rank': rank, 'heat': '%d/%d' % (rank, n),
                'time': '', 'summary': '热榜第 %d 名' % rank,
                'source_id': pid, 'source_group': '热榜聚合',
                'newsnow_status': d.get('status', ''),
            })
        stats[pid] = {'name': name, 'n': n, 'status': d.get('status', '')}
    # persist rank snapshot (history/<date>.json keeps the LAST snapshot of the day per platform)
    os.makedirs(HIST, exist_ok=True)
    snap = {pid: {it['title']: it['rank'] for it in items if it['source_id'] == pid} for pid in ids}
    dayp = os.path.join(HIST, today + '.json')
    day = {}
    if os.path.exists(dayp):
        try:
            day = json.load(open(dayp, encoding='utf-8'))
        except Exception:
            day = {}
    day.setdefault('snapshots', []).append({'ts': datetime.datetime.now().strftime('%H:%M'), 'ranks': snap})
    day['snapshots'] = day['snapshots'][-4:]
    json.dump(day, open(dayp, 'w', encoding='utf-8'), ensure_ascii=False)
    return items, stats


def load_prev_ranks(date_str=None):
    """Latest snapshot strictly before now: the previous snapshot in today's file, else yesterday's last."""
    date_str = date_str or datetime.date.today().strftime('%Y-%m-%d')
    dayp = os.path.join(HIST, date_str + '.json')
    try:
        day = json.load(open(dayp, encoding='utf-8'))
        sn = day.get('snapshots', [])
        if len(sn) >= 2:
            return sn[-2]['ranks']
    except Exception:
        pass
    try:
        files = sorted(f for f in os.listdir(HIST) if f.endswith('.json') and f[:10] < date_str)
        if files:
            day = json.load(open(os.path.join(HIST, files[-1]), encoding='utf-8'))
            if day.get('snapshots'):
                return day['snapshots'][-1]['ranks']
    except Exception:
        pass
    return {}


def annotate_trend(items, prev_ranks):
    """Add `trend` (up/down/new/same) + `prev_rank` to NewsNow items (TrendRadar calculate_rank_trend idea)."""
    for it in items:
        pid = it.get('source_id')
        if not pid:
            continue
        prev = (prev_ranks or {}).get(pid) or {}
        p = prev.get(it['title'])
        if p is None:
            it['trend'] = 'new' if prev else ''
            it['prev_rank'] = None
        elif p > it['rank']:
            it['trend'] = 'up'
            it['prev_rank'] = p
        elif p < it['rank']:
            it['trend'] = 'down'
            it['prev_rank'] = p
        else:
            it['trend'] = 'same'
            it['prev_rank'] = p
    return items


# ---------------- TrendRadar-style weighted keyword hits ----------------
def _load_match_kws():
    try:
        topics = json.load(open(os.path.join(HERE, 'topics.json'), encoding='utf-8')).get('topics', [])
    except Exception:
        topics = []
    kws = []
    for tp in topics:
        for k in tp.get('match', []):
            k = k.strip()
            if k and k.lower() not in [x.lower() for x in kws]:
                kws.append(k)
    return kws


def _hit(low, kw):
    k = kw.lower()
    if k.endswith('-'):
        return k in low
    if re.search(r'[一-鿿]', k):
        return k in low
    return bool(re.search(r'(?<![a-z0-9])' + re.escape(k) + r'(?![a-z0-9])', low))


def calculate_news_weight(ranks, rank_threshold=5, w_rank=0.6, w_freq=0.3, w_hot=0.1):
    """Exact port of TrendRadar trendradar/core/analyzer.py:calculate_news_weight."""
    if not ranks:
        return 0.0
    rank_score_sum = sum(11 - min(r, 10) for r in ranks)
    rank_weight = (rank_score_sum / len(ranks)) * 10
    frequency_weight = min(len(ranks), 10) * 10
    high_rank_count = sum(1 for r in ranks if r <= rank_threshold)
    hotness_weight = (high_rank_count / len(ranks)) * 100
    return rank_weight * w_rank + frequency_weight * w_freq + hotness_weight * w_hot


def weighted_hits(items, rank_threshold=5, top_n=25):
    """Topic keywords hit on hot-list titles, weighted like TrendRadar `count_word_frequency`."""
    kws = _load_match_kws()
    hits = []
    for kw in kws:
        arr = []
        for it in items:
            if not it.get('rank'):
                continue  # only hot-list items (NewsNow) have rank
            if _hit((it.get('title') or '').lower(), kw):
                arr.append(it)
        if not arr:
            continue
        ranks = [x['rank'] for x in arr]
        pubs = list(dict.fromkeys(x.get('source', '') for x in arr))
        hits.append({
            'keyword': kw,
            'weight': round(calculate_news_weight(ranks, rank_threshold), 2),
            'count': len(arr),
            'platforms': pubs,
            'best_rank': min(ranks),
            'items': [{'title': x['title'], 'url': x['url'], 'source': x['source'], 'rank': x['rank'],
                       'trend': x.get('trend', '')} for x in sorted(arr, key=lambda y: y['rank'])[:6]],
        })
    hits.sort(key=lambda h: -h['weight'])
    return hits[:top_n]


def fetch(date_str=None, ids=None, limit=20, workers=12):
    items, stats = fetch_platforms(ids, limit=limit, workers=workers)
    prev = load_prev_ranks(date_str)
    annotate_trend(items, prev)
    return items, stats, weighted_hits(items)


if __name__ == '__main__':
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    t0 = time.time()
    ids = sys.argv[1].split(',') if len(sys.argv) > 1 else None
    items, stats, hits = fetch(ids=ids)
    ok = [k for k, v in stats.items() if v['n']]
    print('platforms ok=%d/%d items=%d elapsed=%.1fs' % (len(ok), len(stats), len(items), time.time() - t0))
    for k, v in stats.items():
        if not v['n']:
            print('  FAIL', k, v.get('err'))
    print('weighted hits:')
    for h in hits[:15]:
        print('  %6.1f  %-14s n=%d best=#%d  %s' % (h['weight'], h['keyword'], h['count'], h['best_rank'], '/'.join(h['platforms'][:4])))
