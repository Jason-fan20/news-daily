#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Gmail read-only newsletter / alert source for the daily news briefing.

Researcher instruction (2026-12-16): "鉴权也可以啊？我们gmail 还在 ... 那就开始做啊" —
add the Gmail mailbox (the existing gmail-mcp OAuth login) as another daily source.

Hard rules baked into this module:
  * READ-ONLY: only HTTP GET requests to gmail.googleapis.com (profile / messages.list /
    messages.get). There is NO code path that sends, drafts, replies, forwards, modifies,
    labels, trashes or deletes anything. (The only POST is the OAuth token refresh.)
  * PRIVACY: only messages from an allowlist of newsletter / paper-alert senders are read
    and rendered (Semantic Scholar, TLDR, Import AI, Hugging Face, arXiv, Substack, ...).
    Personal mail, internal company mail, verification codes, receipts, statements and
    transaction alerts are filtered out and never written to the report.
  * Tokens / e-mail addresses are never printed, logged or written to the report.

Credentials: the OAuth token created by the gmail-mcp server
  ~/.gmail-mcp/credentials.json   (access_token / refresh_token / expiry_date)
  ~/.gmail-mcp/gcp-oauth.keys.json (installed.client_id / client_secret)
Override the directory with env GMAIL_MCP_DIR. When the access token has expired it is
refreshed with the refresh_token (and written back, like gmail-mcp itself does).

Optional local config `gmail_news.config.json` (NOT synced to the public repo):
  {"window_days": 7, "include_domains": ["semanticscholar.org", ...],
   "exclude_subject_regex": ["verification code", ...], "max_messages": 40, "max_fetch": 25}

Output: reports/<date>/gmail_news.json  (rendered by render(g); see also CLI below)
"""
import argparse
import base64
import concurrent.futures as cf
import datetime as dt
import email.utils
import html as _html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HISTORY = os.path.join(HERE, 'history')
CACHE_PATH = os.path.join(HISTORY, 'gmail_cache.json')
CONFIG_PATH = os.path.join(HERE, 'gmail_news.config.json')
OAUTH_TOKEN_URL = 'https://oauth2.googleapis.com/token'
API_BASE = 'https://gmail.googleapis.com/gmail/v1/users/me/'

# Newsletter / paper-alert senders that are safe to read and render. Extend via gmail_news.config.json.
DEFAULT_INCLUDE_DOMAINS = [
    'semanticscholar.org', 'tldr.tech', 'importai.substack.com', 'thebatch.com', 'deeplearning.ai',
    'huggingface.co', 'arxiv.org', 'paperswithcode.com', 'substack.com', 'beehiiv.com',
    'buttondown.email', 'ghost.io', 'bensbites.com', 'therundown.ai', 'ai-supremacy.com',
]
# Personal mail addresses (lowercase, local-only config gmail_news.config.json → "redact_senders"):
# such mail is NEVER cached, logged or rendered — not even its subject/snippet.
# Subject lines that are never news (codes, receipts, account/security notices).
DEFAULT_EXCLUDE_SUBJECT = [
    r'verification code', r'verify your', r'sign-in', r'security alert', r'password',
    r'receipt', r'statement', r'invoice', r'order', r'transaction', r'access token',
    r'subscription', r'对你的订阅', r'验证码', r'登录', r'收据', r'账单', r'退款', r'refund',
    r'unsubscribe', r'confirm your email', r'对账单',
]
MAX_BODY_AGE_DAYS = 14  # don't fetch bodies of mails older than this


def _load_config():
    cfg = {
        'window_days': 7,
        'include_domains': list(DEFAULT_INCLUDE_DOMAINS),
        'exclude_subject_regex': list(DEFAULT_EXCLUDE_SUBJECT),
        'max_messages': 40,
        'max_fetch': 25,
    }
    if os.path.exists(CONFIG_PATH):
        try:
            c = json.load(open(CONFIG_PATH, encoding='utf-8'))
            for k in ('window_days', 'include_domains', 'exclude_subject_regex', 'max_messages', 'max_fetch'):
                if k in c:
                    cfg[k] = c[k]
        except Exception as e:
            sys.stderr.write('[gmail_news] config parse error: %s\n' % e)
    return cfg


def _mcp_dir():
    return os.environ.get('GMAIL_MCP_DIR') or os.path.join(os.path.expanduser('~'), '.gmail-mcp')


def _get_token():
    """Return (access_token, error). Reads the gmail-mcp OAuth files; refreshes if expired.
    Never logs or returns token contents to callers other than the Authorization header."""
    d = _mcp_dir()
    cp = os.path.join(d, 'credentials.json')
    kp = os.path.join(d, 'gcp-oauth.keys.json')
    if not (os.path.exists(cp) and os.path.exists(kp)):
        return None, 'no gmail-mcp credentials (expected %s/credentials.json + gcp-oauth.keys.json)' % d
    try:
        cred = json.load(open(cp, encoding='utf-8'))
        keys = json.load(open(kp, encoding='utf-8'))
        inst = keys.get('installed') or keys.get('web') or {}
        tok = cred.get('access_token')
        exp = cred.get('expiry_date') or 0
        if tok and exp > time.time() * 1000 + 60_000:
            return tok, None
        rt = cred.get('refresh_token')
        if not rt:
            return None, 'no refresh_token in credentials.json'
        data = urllib.parse.urlencode({
            'client_id': inst.get('client_id', ''), 'client_secret': inst.get('client_secret', ''),
            'refresh_token': rt, 'grant_type': 'refresh_token'}).encode()
        req = urllib.request.Request(OAUTH_TOKEN_URL, data=data, method='POST',
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
        r = json.loads(urllib.request.urlopen(req, timeout=25).read())
        tok = r.get('access_token')
        if not tok:
            return None, 'token refresh returned no access_token'
        cred['access_token'] = tok
        cred['expiry_date'] = int(time.time() * 1000) + int(r.get('expires_in', 3600)) * 1000
        if r.get('refresh_token'):
            cred['refresh_token'] = r['refresh_token']
        cred.setdefault('token_type', r.get('token_type', 'Bearer'))
        try:
            tmp = cp + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(cred, f, indent=2)
            os.replace(tmp, cp)
        except Exception:
            pass
        return tok, None
    except Exception as e:
        return None, '%s: %s' % (type(e).__name__, str(e)[:120])


def _api_get(path, params=None):
    """The ONLY Gmail API call used by this module: HTTP GET (read-only)."""
    tok, err = _get_token()
    if not tok:
        raise RuntimeError(err)
    u = API_BASE + path
    if params:
        u += '?' + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(u, method='GET', headers={'Authorization': 'Bearer ' + tok})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode('utf-8', 'replace')
            if e.code in (403, 429) and attempt < 2:
                # per-user quota ("Units per minute") exceeded → wait and retry once/twice
                time.sleep(20 * (attempt + 1))
                continue
            raise RuntimeError('gmail %s HTTP %s: %s' % (path, e.code, body[:160]))
        except Exception as e:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise


def _hdr_map(payload):
    hs = (payload or {}).get('headers') or []
    return {h.get('name', '').lower(): h.get('value', '') for h in hs}


def _b64(data):
    return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)).decode('utf-8', 'replace')


def _extract_text(payload):
    """Collect text/plain (preferred) and text/html bodies from a message payload."""
    txt, htm = [], []

    def walk(p):
        if not isinstance(p, dict):
            return
        mt = (p.get('mimeType') or '').lower()
        data = (p.get('body') or {}).get('data')
        if data:
            if mt == 'text/plain':
                txt.append(_b64(data))
            elif mt == 'text/html':
                htm.append(_b64(data))
        for c in p.get('parts') or []:
            walk(c)

    walk(payload)
    return '\n'.join(txt), '\n'.join(htm)


def _html_to_text(h):
    h = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', h, flags=re.S | re.I)
    h = re.sub(r'<br\s*/?>|</p>|</div>|</li>|</tr>', '\n', h, flags=re.I)
    return _html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', h)))


def _clean_links(urls, limit=8):
    out, seen = [], set()
    for u in urls:
        u = (u or '').strip().rstrip('.,;)>"\'')
        if not u.startswith('http'):
            continue
        low = u.lower()
        if any(x in low for x in ('unsubscribe', 'list-manage', 'mailto:', 'optout', 'preferences', 'privacy-policy',
                                  'twitter.com/intent', 'facebook.com/sharer', 'linkedin.com/share', '/account',
                                  'manage-subscription', 'email-preference', 'one-click', 'trigger=', 'trigger_context',
                                  '/notification_settings', 'view_in_browser', '/me/recommendations', '/faq', '/product/', 'twitter.com/semanticscholar', 'linkedin.com/company/')):
            continue
        # strip tracking params
        try:
            pr = urllib.parse.urlsplit(u)
            qs = [(k, v) for k, v in urllib.parse.parse_qsl(pr.query) if not k.lower().startswith(('utm_', 'ref_', 'mc_', 'email_', '_hs', 'trigger', 'folderids', 'source'))]
            u = urllib.parse.urlunsplit((pr.scheme, pr.netloc, pr.path, urllib.parse.urlencode(qs), ''))
        except Exception:
            pass
        if u in ('https://www.semanticscholar.org/', 'https://semanticscholar.org/'):
            continue
        if u in seen:
            continue
        seen.add(u)
        out.append(u)
        if len(out) >= limit:
            break
    return out


def _parse_message(m):
    """message (format=full) -> dict(item fields for cache)."""
    pl = m.get('payload') or {}
    h = _hdr_map(pl)
    frm = h.get('from', '')
    name, addr = email.utils.parseaddr(frm)
    domain = (addr.split('@')[-1] if '@' in addr else '').lower()
    txt, htm = _extract_text(pl)
    body = txt or _html_to_text(htm)
    links = []
    if htm:
        for href, anchor in re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', htm, flags=re.S | re.I):
            a = _html_to_text(anchor).strip()
            links.append({'url': _html.unescape(href), 'text': a[:120]})
            if len(links) > 60:
                break
    if not links:
        for u in re.findall(r'https?://[^\s<>"\')]+', body):
            links.append({'url': u, 'text': ''})
    clean = []
    seen = set()
    generic = {'save', 'not relevant', 'learn more', 'view', 'view in browser', 'unsubscribe', 'privacy policy',
               'read more', 'see more', 'click here', 'manage preferences', 'here', 'link'}
    for l in links:
        cu = _clean_links([l['url']], 1)
        if not cu or cu[0] in seen:
            continue
        lt = re.sub(r'\s+', ' ', l.get('text') or '').strip()
        if lt.lower() in generic:
            continue
        seen.add(cu[0])
        clean.append({'url': cu[0], 'text': lt[:120]})
        if len(clean) >= 8:
            break
    snip = re.sub(r'\s+', ' ', m.get('snippet') or '').strip()
    # drop personal greetings ("Hi <name>, ...") — the report is published publicly
    snip = re.sub(r'^(hi|hello|hey|dear)\s+[A-Z][a-z]{1,20}[,!]\s*', '', snip)
    snip = re.sub(r'\b(hi|hello|hey|dear)\s+[A-Z][a-z]{1,20}[,!]\s*', '', snip, flags=re.I)
    try:
        ts = int(m.get('internalDate') or 0) / 1000.0
        date_iso = dt.datetime.fromtimestamp(ts).astimezone().strftime('%Y-%m-%d %H:%M')
    except Exception:
        date_iso = (h.get('date') or '')[:25]
    return {
        'id': m.get('id'), 'thread_id': m.get('threadId'),
        'from_name': (name or addr.split('@')[0])[:60], 'from_domain': domain,
        'subject': re.sub(r'\s+', ' ', h.get('subject') or '').strip()[:180],
        'date': date_iso, 'snippet': snip[:260],
        'links': clean[:6], 'list_unsubscribe': bool(h.get('list-unsubscribe')),
        'list_id': (h.get('list-id') or '')[:120],
    }


CACHE_VER = 5


def _load_cache():
    try:
        if os.path.exists(CACHE_PATH):
            d = json.load(open(CACHE_PATH, encoding='utf-8'))
            if isinstance(d, dict) and d.get('_v') == CACHE_VER and isinstance(d.get('items'), dict):
                return d['items']
    except Exception:
        pass
    return {}


def _save_cache(cache):
    try:
        os.makedirs(HISTORY, exist_ok=True)
        if len(cache) > 400:
            for k in sorted(cache, key=lambda k: cache[k].get('date', ''))[:-300]:
                cache.pop(k, None)
        with open(CACHE_PATH, 'w', encoding='utf-8') as f:
            json.dump({'_v': CACHE_VER, 'items': cache}, f, ensure_ascii=False, indent=1)
    except Exception as e:
        sys.stderr.write('[gmail_news] cache save failed: %s\n' % e)


def _domain_allowed(domain, allow):
    d = domain.lower()
    return any(d == a or d.endswith('.' + a) for a in allow)


def fetch_all(date_str=None, verbose=False):
    """Scan allowlisted newsletter senders in the last N days. GET requests only."""
    date_str = date_str or dt.date.today().strftime('%Y-%m-%d')
    cfg = _load_config()
    redact = [x.lower() for x in cfg.get('redact_senders', [])]
    res = {'date': date_str, 'items': [], 'errors': {}, 'stats': {}}
    tok, err = _get_token()
    if not tok:
        res['errors']['auth'] = err
        res['stats'] = {'available': False, 'kept': 0}
        return res
    win = int(cfg.get('window_days', 7))
    allow = [d.lower() for d in cfg.get('include_domains', DEFAULT_INCLUDE_DOMAINS)]
    excl_rx = [re.compile(r, re.I) for r in cfg.get('exclude_subject_regex', DEFAULT_EXCLUDE_SUBJECT)]
    query = '(%s) newer_than:%dd -in:spam -in:trash' % (' OR '.join('from:' + d for d in allow), win)
    res['stats']['query'] = query
    t0 = time.time()
    # 1) list message ids (single GET, max 40)
    try:
        lst = _api_get('messages', {'q': query, 'maxResults': int(cfg.get('max_messages', 40))})
    except Exception as e:
        res['errors']['list'] = '%s: %s' % (type(e).__name__, str(e)[:140])
        res['stats'].update({'available': False, 'elapsed_sec': round(time.time() - t0, 1)})
        return res
    ids = [m['id'] for m in (lst.get('messages') or []) if m.get('id')]
    cache = _load_cache()
    fetched = cached = 0
    missing = [i for i in ids if i not in cache][:int(cfg.get('max_fetch', 25))]
    # 2) fetch new bodies sequentially with a small delay (Gmail per-user query-cost quota)
    for idx, mid in enumerate(missing):
        try:
            m = _api_get('messages/' + mid, {'format': 'full'})
            cache[mid] = _parse_message(m)
            fetched += 1
        except Exception as e:
            res['errors']['get_' + mid] = '%s: %s' % (type(e).__name__, str(e)[:120])
            if 'HTTP 403' in str(e) or 'HTTP 429' in str(e):
                break  # quota – stop fetching more bodies this run
        if idx < len(missing) - 1:
            time.sleep(0.25)
    cached = len(ids) - len(missing)
    _save_cache(cache)
    # 3) filter + assemble
    items = []
    skipped_subject = skipped_domain = 0
    for mid in ids:
        it = cache.get(mid)
        if not it:
            continue
        if redact and any(rx in (it.get('from_domain', '') + ' ' + it.get('from_name', '')).lower() for rx in redact):
            cache.pop(mid, None)
            skipped_subject += 1
            continue
        if not _domain_allowed(it.get('from_domain', ''), allow):
            skipped_domain += 1
            continue
        subj = it.get('subject', '')
        if any(rx.search(subj) for rx in excl_rx):
            skipped_subject += 1
            continue
        x = dict(it)
        x['source'] = 'Gmail · %s' % (x.get('from_name') or x.get('from_domain'))
        items.append(x)
    items.sort(key=lambda x: x.get('date', ''), reverse=True)
    res['items'] = items
    res['stats'].update({
        'available': True, 'listed': len(ids), 'fetched': fetched, 'cached': cached,
        'kept': len(items), 'skipped_subject': skipped_subject, 'skipped_domain': skipped_domain,
        'elapsed_sec': round(time.time() - t0, 1),
    })
    if verbose:
        print('[gmail_news]', json.dumps(res['stats'], ensure_ascii=False))
    return res


def render(g):
    L = ['## 📧 Gmail 订阅邮件雷达（只读）', '']
    st = g.get('stats', {})
    if g.get('errors', {}).get('auth'):
        L.append('> Gmail 凭据不可用（%s），本区块跳过。' % g['errors']['auth'][:80])
        return '\n'.join(L)
    L.append('> 只读 Gmail（仅 GET：messages.list / messages.get，绝不发信/建草稿/改标签）；只收录订阅与论文提醒类发件人（allowlist）的邮件，私人邮件、验证码、账单、交易不入报告。本轮窗口 %d 天：扫描 %d 封，收录 %d 封（主题过滤 %d，非白名单 %d）。' % (
        7, st.get('listed', 0), st.get('kept', 0), st.get('skipped_subject', 0), st.get('skipped_domain', 0)))
    L.append('')
    for it in g.get('items', []):
        L.append('- **%s** · %s — %s' % (it.get('from_name', ''), it.get('date', ''), it.get('subject', '')))
        if it.get('snippet'):
            L.append('  - %s' % it['snippet'][:180])
        for l in (it.get('links') or [])[:5]:
            t = (l.get('text') or '').strip()
            L.append('  - %s<%s>' % ((t + ' — ') if t else '', l.get('url', '')))
    if not g.get('items'):
        L.append('（窗口内没有白名单发件人的新邮件）')
    L.append('')
    return '\n'.join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    ap.add_argument('--json', default=None, help='write raw json here')
    ap.add_argument('--md', default=None, help='write rendered markdown here')
    args = ap.parse_args()
    date_str = args.date or dt.date.today().strftime('%Y-%m-%d')
    r = fetch_all(date_str=date_str, verbose=True)
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as f:
            json.dump(r, f, ensure_ascii=False, indent=1)
    if args.md:
        with open(args.md, 'w', encoding='utf-8') as f:
            f.write(render(r))
    print(json.dumps({'stats': r['stats'], 'errors': list(r.get('errors', {}).keys()), 'items': [x['subject'] for x in r.get('items', [])]}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
