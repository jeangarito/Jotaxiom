"""Token metadata (the pump.fun CreateEvent `uri`, usually IPFS) -> description, image and social links, and X link parsing."""
import re
import httpx

_TWEET = re.compile(r'(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,20})/status(?:es)?/(\d{5,25})', re.I)
_TWEET_NOUSER = re.compile(r'(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/i/(?:web/)?status(?:es)?/(\d{5,25})', re.I)   # x.com/i/web/status/ID
_COMMUNITY = re.compile(r'(?:https?://)?(?:www\.)?(?:x|twitter)\.com/i/communities/(\d{5,25})', re.I)
_PROFILE = re.compile(r'(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,20})/?(?:\?.*)?$', re.I)
_RESERVED = {'i', 'home', 'search', 'explore', 'intent', 'share', 'hashtag', 'settings', 'messages', 'notifications'}


def parse_x_link(url: str | None) -> dict | None:
    """{'kind': 'tweet'|'profile'|'community', ...} or None if it is not an X link."""
    if not url:
        return None
    u = url.strip()
    m = _TWEET.search(u)
    if m:
        return {'kind': 'tweet', 'user': m.group(1), 'tweet_id': m.group(2), 'url': f'https://x.com/{m.group(1)}/status/{m.group(2)}'}
    m = _TWEET_NOUSER.search(u)
    if m:        # a post link without its author: FxTwitter finds the post by its id whatever name is in the path
        return {'kind': 'tweet', 'user': 'i', 'tweet_id': m.group(1), 'url': f'https://x.com/i/status/{m.group(1)}'}
    m = _COMMUNITY.search(u)
    if m:
        return {'kind': 'community', 'community_id': m.group(1), 'url': f'https://x.com/i/communities/{m.group(1)}'}
    m = _PROFILE.search(u)
    if m and m.group(1).lower() not in _RESERVED:
        return {'kind': 'profile', 'user': m.group(1), 'url': f'https://x.com/{m.group(1)}'}
    return None


def _cid_path(uri: str) -> str | None:
    if uri.startswith('ipfs://'):
        return uri[7:].lstrip('/')
    m = re.search(r'/ipfs/([A-Za-z0-9]+.*)$', uri)
    return m.group(1) if m else None


def gateway_url(uri: str, gateway: str) -> str:
    """ipfs://CID or https://<any gateway>/ipfs/CID -> the given gateway."""
    p = _cid_path(uri)
    return gateway + p if p else uri


def candidate_urls(uri: str, gateways: str) -> list[str]:
    """Gateways in order (comma-separated), then the original URI. ipfs.io stopped serving files in 2026 (429), so it is skipped."""
    out = []
    if _cid_path(uri):
        for g in [g.strip() for g in gateways.split(',') if g.strip()]:
            if 'ipfs.io/' not in g:
                out.append(gateway_url(uri, g if g.endswith('/') else g + '/'))
    if 'ipfs.io/' not in uri:
        out.append(uri)
    return [u for u in dict.fromkeys(out) if u.startswith('http')]


def normalize(raw: dict) -> dict:
    def s(k, n=400):
        v = raw.get(k)
        return v.strip()[:n] if isinstance(v, str) else ''
    links = {'twitter': s('twitter'), 'telegram': s('telegram'), 'website': s('website')}
    # Some launchers put the X link in "website" or in the description.
    x = parse_x_link(links['twitter']) or parse_x_link(links['website'])
    if not x:
        for m in re.finditer(r'https?://\S+', s('description', 1000)):
            x = parse_x_link(m.group(0).rstrip(').,'))
            if x:
                break
    return {'description': s('description', 1000), 'image': s('image'), 'links': links, 'x': x}


async def fetch_metadata(client: httpx.AsyncClient, uri: str, gateway: str) -> dict | None:
    if not uri or not uri.startswith(('http', 'ipfs://')):
        return None
    for url in candidate_urls(uri, gateway):
        try:
            r = await client.get(url, timeout=8.0, follow_redirects=True)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, dict):
                    return normalize(data)
        except (httpx.HTTPError, ValueError):
            continue
    return None
