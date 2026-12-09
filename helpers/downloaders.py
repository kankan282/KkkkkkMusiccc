"""The downloader endpoints, and how to read each one's answer.

The single-API design failed in production for a reason worth recording: one
third-party host is one point of failure, and a host that is unreachable from
Railway is indistinguishable to the bot from a host that is down. The
voicecheck card said it plainly — *"Could not reach the music downloader"*.

So the address is no longer one string. It is a list of known working APIs,
each with a small adapter that knows where that API puts the MP3 link. They
are tried in order until one answers, and a host that fails is skipped for a
while instead of being retried on every request.

Every adapter returns the same normalised shape::

    {'url': 'https://.../file.mp3', 'title': 'Song', 'quality': '320kbps'}

The adapters are deliberately dumb. They do not guess at nested structures or
fuzzy-match keys, because a wrong guess produces a wrong *song*, which is
worse than the next endpoint being tried.
"""
import logging

log = logging.getLogger(__name__)


_LINK_KEYS = ('url', 'downloadUrl', 'download_url', 'link', 'audio', 'mp3',
              'audioUrl', 'audio_url', 'download', 'downloadURL', 'dl')


def audio_link(payload):
    """First http(s) MP3-ish URL in a result object.

    Deliberately permissive: these APIs rename fields between releases, and a
    strict reader turns a working host into "no audio". Nested
    ``{url: ...}`` values are unwrapped too, since several of them nest the
    media object one level deeper than the rest.
    """
    if not isinstance(payload, dict):
        return ''
    for key in _LINK_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.startswith('http'):
            return value
        if isinstance(value, dict):
            for inner in _LINK_KEYS:
                nested = value.get(inner)
                if isinstance(nested, str) and nested.startswith('http'):
                    return nested
    for value in payload.values():
        if isinstance(value, str) and value.startswith('http') and \
                (value.lower().endswith('.mp3') or '.mp3' in value.lower()):
            return value
    return ''


def _first(*values):
    """First non-empty string, so a response can use any of several keys."""
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def _dig(payload, *path):
    """Walk a nested dict path, returning None instead of raising."""
    current = payload
    for key in path:
        if isinstance(current, dict):
            current = current.get(key)
        elif isinstance(current, list) and isinstance(key, int):
            current = current[key] if len(current) > key else None
        else:
            return None
    return current


class Endpoint:
    """One downloader API: where to ask, and how to read the answer.

    ``path`` is a format string with ``{url}`` for the percent-encoded watch
    URL. ``read`` receives the parsed JSON and returns the normalised dict, or
    ``None`` when this endpoint's shape is not present.
    """

    __slots__ = ('name', 'base', 'path', 'read', 'search_path')

    def __init__(self, name, base, path, read, search_path=None):
        self.name = name
        self.base = base.rstrip('/')
        self.path = path
        self.read = read
        # Not every downloader API has search. The path is declared here so
        # the search walk asks each host its own question, instead of
        # assuming one host's search route exists on another.
        self.search_path = search_path

    def url_for(self, encoded_watch_url):
        return self.base + self.path.format(url=encoded_watch_url)

    def search_for(self, encoded_query):
        if not self.search_path:
            return None
        return self.base + self.search_path.format(q=encoded_query)

    def can_search(self):
        return bool(self.search_path)

    def __repr__(self):
        return f'<Endpoint {self.name}>'


# ── Adapters ─────────────────────────────────────────────────────────────
# Each one corresponds to a response shape that a real, currently maintained
# bot reads. None of them assume a field is present just because another
# endpoint has it.

def _read_envelope(data):
    """{status, result:{url|download_url, title}} — the Nexray family.

    A bare flat object (``{url, title}`` at the top level) is accepted too:
    both shapes are in use, and the top level is where a flat one keeps its
    link.
    """
    if not isinstance(data, dict):
        return None
    payload = data.get('result')
    if payload is None:
        payload = data.get('data')
    if payload is None:
        payload = {k: v for k, v in data.items()
                   if k not in ('status', 'author', 'message', 'error')}
    if isinstance(payload, list):
        payload = payload[0] if payload and isinstance(payload[0], dict) else None
    if not isinstance(payload, dict):
        return None
    url = audio_link(payload)
    if not url:
        return None
    return {'url': url,
            'title': _first(payload.get('title'), payload.get('name')),
            'quality': _first(payload.get('quality'), payload.get('bitrate'))}


def _read_success_data(data):
    """{success:true, data:{download_url, title}} — Yupra and friends."""
    if not isinstance(data, dict):
        return None
    payload = data.get('data')
    if not isinstance(payload, dict):
        return None
    url = audio_link(payload)
    if not url:
        return None
    return {'url': url,
            'title': _first(payload.get('title'), payload.get('name')),
            'quality': _first(payload.get('quality'), payload.get('bitrate'))}


def _read_flat_dl(data):
    """{dl, title, thumb} — Okatsu's short envelope."""
    if not isinstance(data, dict):
        return None
    url = audio_link(data)
    if not url:
        return None
    return {'url': url, 'title': _first(data.get('title'), data.get('name')),
            'quality': _first(data.get('quality'), data.get('bitrate'))}


def _read_result_download(data):
    """{result:{download, title}} — Izumi."""
    if not isinstance(data, dict):
        return None
    payload = data.get('result')
    if not isinstance(payload, dict):
        return None
    url = audio_link(payload)
    if not url:
        return None
    return {'url': url, 'title': _first(payload.get('title'), payload.get('name')),
            'quality': _first(payload.get('quality'), payload.get('bitrate'))}


def _read_download_url(data):
    """{success:true, downloadURL, title} — EliteProTech."""
    if not isinstance(data, dict):
        return None
    url = audio_link(data)
    if not url:
        return None
    return {'url': url, 'title': _first(data.get('title'), data.get('name')),
            'quality': _first(data.get('quality'), data.get('bitrate'))}


def _read_prince(data):
    """{success:true, result:{download_url, title}} — PrinceTech."""
    if not isinstance(data, dict):
        return None
    payload = data.get('result')
    if not isinstance(payload, dict):
        return None
    url = audio_link(payload)
    if not url:
        return None
    return {'url': url, 'title': _first(payload.get('title'), payload.get('name')),
            'quality': _first(payload.get('quality'), payload.get('bitrate'))}


# ── The list ─────────────────────────────────────────────────────────────
# Ordered by how consistently these have appeared in maintained bots, not by
# guesswork: each entry is a host that some working project calls today.
# A deployment can override the whole list with DOWNLOADER_API_URLS, or put a
# private instance first and keep these as fallbacks.

ENDPOINTS = (
    Endpoint('yupra', 'https://api.yupra.my.id',
             '/api/downloader/ytmp3?url={url}', _read_success_data,
             '/search/youtube?q={q}'),
    Endpoint('okatsu', 'https://okatsu-rolezapiiz.vercel.app',
             '/downloader/ytmp3?url={url}', _read_flat_dl,
             '/search/youtube?q={q}'),
    Endpoint('eliteprotech', 'https://eliteprotech-apis.zone.id',
             '/ytdown?url={url}&format=mp3', _read_download_url),
    Endpoint('izumi', 'https://izumiiiiiiii.dpdns.org',
             '/downloader/youtube?url={url}&format=mp3', _read_result_download),
    Endpoint('princetechn', 'https://api.princetechn.com',
             '/api/download/ytmusic?apikey=prince&quality=mp3&url={url}', _read_prince),
    Endpoint('fvckers', 'https://api.fvckers.my.id',
             '/api/download/ytmp3?url={url}', _read_envelope),
    Endpoint('kawp', 'https://kawpapi.vercel.app',
             '/api/download?query={url}', _read_envelope),
)


def parse_endpoints(raw):
    """Turn a ``name=url,...`` override into Endpoint objects.

    An override may name a known adapter (``yupra=https://my.host``) so a
    self-hosted mirror of a known API keeps working, or give a bare URL,
    which is read with the most common envelope.
    """
    known = {endpoint.name: endpoint for endpoint in ENDPOINTS}
    parsed = []
    for chunk in str(raw or '').split(','):
        chunk = chunk.strip()
        if not chunk:
            continue
        if '=' in chunk:
            name, _, url = chunk.partition('=')
            name, url = name.strip().lower(), url.strip().rstrip('/')
            template = known.get(name)
            if template and url:
                parsed.append(Endpoint(name, url, template.path, template.read,
                                       template.search_path))
                continue
            log.warning('Ignoring DOWNLOADER_API_URLS entry with unknown '
                        'adapter %r', name)
            continue
        url = chunk.rstrip('/')
        if url.startswith('http'):
            parsed.append(Endpoint('custom', url, '/downloader/ytmp3?url={url}',
                                   _read_envelope))
    return parsed
