"""Strict, opt-in entry-page detection. No browser dependencies in this module."""
from __future__ import annotations
from dataclasses import dataclass
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

MIN_BUNDLE_ID_LENGTH = 5
MAX_ENTRY_BYTES = 8 * 1024 * 1024

@dataclass(frozen=True)
class EntryPage:
    url: str
    html: str

@dataclass(frozen=True)
class BundleMatch:
    scripts: tuple[str, ...] = ()
    styles: tuple[str, ...] = ()
    @property
    def supported(self):
        return bool(self.scripts and self.styles)

class BundleParser(HTMLParser):
    def __init__(self, url):
        super().__init__(convert_charrefs=True)
        self.base = url
        self.have_base = False
        self.references = []
    def handle_starttag(self, tag, attributes):
        attrs = {}
        for key, value in attributes:
            attrs.setdefault(key, value)
        if tag == 'base' and not self.have_base and attrs.get('href'):
            self.base = urljoin(self.base, attrs['href'])
            self.have_base = True
        if tag == 'script' and attrs.get('src'):
            self.references.append(('js', attrs['src']))
        if tag == 'link' and 'stylesheet' in (attrs.get('rel') or '').lower().split() and attrs.get('href'):
            self.references.append(('css', attrs['href']))
    handle_startendtag = handle_starttag

def detect_bundles(html: str, url: str) -> BundleMatch:
    parser = BundleParser(url)
    parser.feed(html)
    found = {'js': [], 'css': []}
    for kind, reference in parser.references:
        absolute = urljoin(parser.base, reference)
        parsed = urlsplit(absolute)
        if parsed.scheme not in {'http', 'https'}:
            continue
        pattern = rf'/assets/index-[A-Za-z0-9]{{{MIN_BUNDLE_ID_LENGTH},}}\.{kind}'
        if re.fullmatch(pattern, parsed.path) and absolute not in found[kind]:
            found[kind].append(absolute)
    return BundleMatch(tuple(found['js']), tuple(found['css']))

def probe_entry(settings) -> EntryPage:
    request = Request(settings.url, headers={'User-Agent': settings.user_agent, 'Accept': 'text/html'})
    open_request = settings.cookie_session.open if settings.cookies_text.strip() else urlopen
    with open_request(request, timeout=20) as response:
        content_type = response.headers.get_content_type()
        if content_type not in {'text/html', 'application/xhtml+xml'}:
            return EntryPage(response.url, '')
        # A redirect to another host must not widen the selected site's scope.
        if urlsplit(response.url).netloc != urlsplit(settings.url).netloc:
            return EntryPage(response.url, '')
        body = response.read(MAX_ENTRY_BYTES + 1)
        if len(body) > MAX_ENTRY_BYTES:
            raise ValueError('A página inicial excede o limite de detecção.')
        return EntryPage(response.url, body.decode(response.headers.get_content_charset() or 'utf-8', errors='replace'))

def select_backend(settings, probe=None, detector=None):
    """The single decision gate; disabled means neither collaborator is called."""
    if not settings.detect_frameworks:
        return None
    entry = (probe or probe_entry)(settings)
    match = (detector or detect_bundles)(entry.html, entry.url)
    return entry if match.supported else None