"""Bounded headless capture and validation; only static response bodies are saved."""
from __future__ import annotations
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher
import fnmatch
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import io
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from framework_assets import (API_KINDS, STATIC_KINDS, MAX_RESOURCE_BYTES, ResourceStore,
    canonical, css_references, html_resource_references, js_asset_references, js_references, js_api_references, is_api_url, origin, resource_kind, page_file, rewrite_css, rewrite_html, rewrite_js, slug)
from framework_server import PreviewServer
from site_audit import write_report

REPORT_NAME = 'SITECLONER-framework-validacao.txt'
DANGEROUS = re.compile(r'delet|exclu|remov|apagar|compr|\bbuy\b|purchase|checkout|pagar|payment|transfer|confirm|enviar|submit|salvar|\bsave\b|logout|sign.?out|subscribe|inscrever|aceitar|accept|install|download|baixar', re.I)
NON_PAGE = re.compile(r'\.(?:js|mjs|css|json|map|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|otf|mp[34]|webm|pdf|zip|gz|exe|dmg|xml|txt|csv|wasm)(?:$|\?)', re.I)

@dataclass(frozen=True)
class CaptureLimits:
    max_pages: int = 80
    max_depth: int = 8
    max_actions_per_page: int = 12
    max_actions_total: int = 120
    max_resources: int = 2500
    max_total_bytes: int = 256 * 1024 * 1024
    seconds: int = 300
    settle_ms: int = 450
    navigation_ms: int = 20000
    repair_attempts: int = 2

class CaptureCancelled(Exception): pass
class CaptureFailure(Exception): pass

@dataclass
class PageCapture:
    url: str
    path: str
    original_html: str
    text_length: int
    actions: list
    javascript_errors: int
    rendered_text: str = ""
    rendered_image: bytes | None = None

@dataclass
class CaptureResult:
    server: PreviewServer
    validated_pages: int
    validated_actions: int
    limitations: int
    complete: bool

def browser_executable():
    root = Path(__file__).resolve().parent / 'bin/playwright'
    names = ('chrome-headless-shell.exe', 'headless_shell.exe', 'headless_shell', 'chrome-headless-shell')
    for name in names:
        candidates = sorted(root.glob('chromium_headless_shell-*/**/' + name))
        if candidates:
            return candidates[-1]
    raise CaptureFailure('O Chromium headless não está incluído nesta instalação. Será usado o clonador tradicional.')

@contextmanager
def runtime_playwright():
    import playwright
    from playwright.sync_api import sync_playwright
    # Node realpath traversal can fail at the root of UNC virtual volumes.
    # Scope documented module-path options to this process/session only.
    previous = os.environ.get('NODE_OPTIONS')
    unc = os.name == 'nt' and str(playwright.__file__).startswith('\\\\')
    if unc:
        options = (previous or '').split()
        for flag in ('--preserve-symlinks-main', '--preserve-symlinks'):
            if flag not in options: options.append(flag)
        os.environ['NODE_OPTIONS'] = ' '.join(options)
    try:
        with sync_playwright() as session:
            yield session
    finally:
        if unc:
            if previous is None: os.environ.pop('NODE_OPTIONS', None)
            else: os.environ['NODE_OPTIONS'] = previous

def start_browser(playwright):
    # There are deliberately no headed, external-browser or security-bypass modes.
    return playwright.chromium.launch(headless=True, executable_path=str(browser_executable()))

FINGERPRINT = '''() => JSON.stringify({text: (document.body?.innerText || '').slice(0, 100000),
  controls: [...document.querySelectorAll('[aria-expanded],[aria-selected],details')].map(e => [e.id,e.getAttribute('aria-expanded'),e.getAttribute('aria-selected'),e.open])})'''
ACTION_CANDIDATES = r'''() => {
  const selector = e => {
    if (e.id) return '#' + CSS.escape(e.id);
    const parts = [];
    while (e && e !== document.body) {
      let n = 1, p = e;
      while ((p = p.previousElementSibling)) if (p.tagName === e.tagName) n++;
      parts.unshift(e.tagName.toLowerCase() + ':nth-of-type(' + n + ')');
      e = e.parentElement;
    }
    return 'body > ' + parts.join(' > ');
  };
  return [...document.querySelectorAll('button,summary,[role="tab"],input[type="search"],[role="searchbox"],select')].slice(0,160).map(e => ({
    selector:selector(e), tag:e.tagName.toLowerCase(), type:e.type || '', role:e.getAttribute('role') || '',
    label:(e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || '').slice(0,100),
    controls:e.hasAttribute('aria-controls') || e.hasAttribute('aria-haspopup') || e.hasAttribute('data-bs-toggle'),
    disabled:e.disabled || e.getAttribute('aria-disabled') === 'true',
    inForm:!!e.form || !!e.closest('form'), visible:!!(e.getClientRects().length),
    options:e.tagName === 'SELECT' ? [...e.options].filter(o => !o.disabled && o.value).map(o => o.value).slice(0,2) : []
  }));
}'''

def safe_action(candidate):
    if candidate['disabled'] or not candidate['visible'] or DANGEROUS.search(candidate['label']):
        return None
    if candidate['tag'] == 'input' and candidate['type'] == 'search' or candidate['role'] == 'searchbox':
        return {'selector': candidate['selector'], 'kind': 'fill', 'value': 'teste'}
    if candidate['inForm'] or (candidate['tag'] == 'input' and candidate['type'] in {'submit', 'reset'}):
        return None
    if candidate['tag'] == 'select' and candidate['options'] and re.search(r'filtr|filter|sort|orden', candidate['label'], re.I):
        return {'selector': candidate['selector'], 'kind': 'select', 'value': candidate['options'][0]}
    if candidate['tag'] == 'summary' or candidate['role'] == 'tab' or candidate['controls'] or re.search(r'menu|abrir|open|fechar|close|pr[oó]xim|next|anterior|previous|filtr|filter|mais|more|buscar|search', candidate['label'], re.I):
        return {'selector': candidate['selector'], 'kind': 'click'}
    return None

class FrameworkCloner:
    def __init__(self, settings, entry, emit, cancelled, limits=None):
        self.settings, self.entry, self.emit, self.cancelled = settings, entry, emit, cancelled
        self.limits = limits or CaptureLimits()
        self.stage = Path(tempfile.mkdtemp(prefix='.sitecloner-capture-', dir=settings.folder.parent))
        self.store = ResourceStore(self.stage)
        self.pages = {}
        self.documents = {}
        self.document_resources = {}
        self.api_metadata = set()
        self.api_urls = set()
        self.store.api_urls = self.api_urls
        self.limitations = set()
        self.failed_static = set()
        self.total_bytes = 0
        self.action_count = 0
        self.started = time.monotonic()
        self.published = False
        self.validated_pages = 0
        self.validated_actions = 0
        self.repairs = 0
        self.browser = None
        self.validation_origin = None
        self.tracker_rules = ()
        if settings.block_trackers:
            from cloner import TRACKER_RULES
            self.tracker_rules = tuple(rule[1:] for rule in TRACKER_RULES)
    def checkpoint(self):
        if self.cancelled.is_set(): raise CaptureCancelled()
        if time.monotonic() - self.started > self.limits.seconds:
            raise CaptureFailure('Foi atingido o limite de tempo da captura especializada.')
    def allowed_resource(self, url):
        parsed = urlsplit(url)
        if is_api_url(url) or parsed.scheme + "://" + parsed.netloc + parsed.path in self.api_urls: return False
        if parsed.scheme not in {'http', 'https'}: return False
        if any(fnmatch.fnmatch((parsed.netloc + parsed.path + ('?' + parsed.query if parsed.query else '')).lower(), rule.lower()) for rule in self.tracker_rules): return False
        return not self.settings.preserve_external or origin(url) == origin(self.entry.url)
    def route(self, route):
        request = route.request
        parsed = urlsplit(request.url)
        if request.resource_type in API_KINDS or is_api_url(request.url):
            self.api_urls.add(parsed.scheme + '://' + parsed.netloc + parsed.path)
        # All automation is read-only, including handlers triggered during loading.
        if request.method.upper() not in {'GET', 'HEAD', 'OPTIONS'} or DANGEROUS.search(unquote_path(parsed.path + '?' + parsed.query + '#' + parsed.fragment)):
            self.limitations.add('Requisições potencialmente destrutivas foram bloqueadas durante a exploração automática.')
            route.abort()
        elif request.is_navigation_request() and request.frame.parent_frame is None and origin(request.url) not in {origin(self.entry.url), self.validation_origin}:
            route.abort()
        elif self.tracker_rules and any(fnmatch.fnmatch((parsed.netloc + parsed.path + ('?' + parsed.query if parsed.query else '')).lower(), rule.lower()) for rule in self.tracker_rules):
            route.abort()
        else:
            route.continue_()
    def api_headers(self, response):
        request = response.request
        if request.resource_type not in API_KINDS and not is_api_url(request.url): return
        parsed = urlsplit(request.url)
        self.api_metadata.add((request.method, parsed.scheme + '://' + parsed.netloc + parsed.path, response.status))
        if response.status >= 400:
            self.limitations.add('Uma API original respondeu com erro; sua resposta não foi salva nem substituída.')
    def websocket_metadata(self, socket):
        parsed = urlsplit(socket.url)
        address = parsed.scheme + '://' + parsed.netloc + parsed.path
        self.api_urls.add(address)
        self.api_metadata.add(('WEBSOCKET', address, 101))
    def api_failure(self, request):
        if request.resource_type not in API_KINDS and not is_api_url(request.url): return
        parsed = urlsplit(request.url)
        if self.tracker_rules and any(fnmatch.fnmatch((parsed.netloc + parsed.path).lower(), rule.lower()) for rule in self.tracker_rules): return
        self.api_metadata.add((request.method, parsed.scheme + '://' + parsed.netloc + parsed.path, 0))
        self.limitations.add('Uma API não pôde ser acessada na origem ou na cópia; podem existir restrições de rede, autenticação ou CORS.')
    def finished_request(self, request):
        if self.cancelled.is_set(): return
        kind = request.resource_type
        # API metadata is already available from response headers. Never issue
        # another protocol request for API bodies, especially during shutdown.
        if kind in API_KINDS or is_api_url(request.url): return
        if kind not in STATIC_KINDS or not self.allowed_resource(request.url): return
        try:
            response = request.response()
        except Exception:
            return
        if response is None: return
        if kind not in STATIC_KINDS or request.method != 'GET' or not self.allowed_resource(response.url): return
        if canonical(response.url) in self.store.items: return
        if len(self.store.items) >= self.limits.max_resources:
            self.limitations.add('Foi atingido o limite de recursos estáticos.'); return
        mime = response.headers.get('content-type', '').split(';')[0].lower()
        if 'json' in mime or mime.startswith('text/html'):
            self.limitations.add('Uma URL de recurso respondeu com dados não estáticos; seu conteúdo não foi salvo.'); return
        if response.status >= 400:
            self.failed_static.add(canonical(response.url)); return
        if response.status == 206:
            # A byte range must never be published as if it were a complete file.
            self.fetch_dependency(response.url, kind)
            if canonical(response.url) not in self.store.items:
                self.limitations.add('Um recurso de mídia parcial foi mantido na origem por não poder ser capturado integralmente.')
            return
        try:
            length = int(response.headers.get('content-length', '0'))
            if length > MAX_RESOURCE_BYTES:
                self.limitations.add('Um recurso excedeu o limite de tamanho.'); return
            data = response.body()
            if self.total_bytes + len(data) > self.limits.max_total_bytes:
                self.limitations.add('Foi atingido o limite total de recursos.'); return
            self.store.put(response.url, kind, data, mime)
            self.total_bytes += len(data)
        except Exception:
            self.failed_static.add(canonical(response.url))
    def settle(self, page):
        self.checkpoint()
        # DOM-content-loaded plus bounded settling, never an unbounded networkidle.
        page.wait_for_timeout(self.limits.settle_ms)
        previous = None
        for _ in range(4):
            self.checkpoint()
            fingerprint = page.evaluate(FINGERPRINT)
            if fingerprint == previous: break
            previous = fingerprint
            page.wait_for_timeout(100)
        return previous
    def context(self, browser, capture):
        context = browser.new_context(user_agent=self.settings.user_agent, viewport={'width': 1280, 'height': 850}, service_workers='block', accept_downloads=False)
        if self.settings.cookies_text.strip():
            context.add_cookies(self.settings.cookie_session.browser_cookies())
        context.route('**/*', self.route)
        if capture: context.on('requestfinished', self.finished_request)
        context.on('requestfailed', self.api_failure)
        context.on('response', self.api_headers)
        page = context.new_page()
        page.on('dialog', lambda dialog: dialog.dismiss())
        page.on('websocket', self.websocket_metadata)
        page.on('download', lambda download: download.cancel())
        context.on('page', lambda popup: popup.close())
        return context, page
    def eligible_page(self, url):
        try:
            parsed = urlsplit(url)
            return parsed.scheme in {'http', 'https'} and origin(url) == origin(self.entry.url) and not is_api_url(url) and not NON_PAGE.search(parsed.path) and not DANGEROUS.search(unquote_path(parsed.path + '?' + parsed.query + '#' + parsed.fragment))
        except ValueError:
            return False
    def discover_links(self, page):
        return page.eval_on_selector_all('a[href]', '(nodes) => nodes.map(n => n.href).slice(0,500)')
    def discover_document_resources(self, text, base):
        # Keep only static URL metadata from the DOM; never save its API data.
        for url, kind in html_resource_references(text, base):
            if len(self.document_resources) >= self.limits.max_resources: break
            self.document_resources.setdefault(url, kind)
    def perform(self, page, action):
        locator = page.locator(action['selector']).first
        if not locator.count() or not locator.is_visible(): return False
        if action['kind'] == 'fill': locator.fill(action['value'], timeout=1800)
        elif action['kind'] == 'select': locator.select_option(action['value'], timeout=1800)
        else: locator.click(timeout=1800, no_wait_after=True)
        return True
    def capture_pages(self, browser):
        context, page = self.context(browser, True)
        errors = []
        page.on('pageerror', lambda error: errors.append(type(error).__name__))
        queue = deque([(self.entry.url, 0)])
        queued = {self.entry.url}
        try:
            while queue and len(self.pages) < self.limits.max_pages:
                self.checkpoint()
                url, depth = queue.popleft()
                if url in self.pages: continue
                self.emit('status', f'Capturando página moderna {len(self.pages) + 1}…')
                error_start = len(errors)
                try:
                    response = page.goto(url, wait_until='domcontentloaded', timeout=self.limits.navigation_ms)
                    if (response is not None and response.status >= 400) or not self.eligible_page(page.url):
                        self.limitations.add('Uma rota não pôde ser aberta na origem.'); continue
                    # Hash navigation returns no response. Reuse only the original
                    # main HTML document, never API data or a rendered snapshot.
                    if response is None:
                        original_html = self.documents.get(canonical(page.url))
                        if original_html is None: continue
                    else:
                        original_html = response.text()
                        self.documents[canonical(page.url)] = original_html
                    if len(original_html.encode('utf-8')) > 8 * 1024 * 1024:
                        self.limitations.add('Uma página excedeu o limite de HTML.'); continue
                    self.settle(page)
                    actual_url = page.url
                    rendered_dom = page.content()  # In-memory analysis only; no API-derived snapshots on disk.
                    self.discover_document_resources(original_html, actual_url)
                    self.discover_document_resources(rendered_dom, actual_url)
                    original_text = page.locator('body').inner_text(timeout=3000).strip()
                    text_length = len(original_text)
                    capture = PageCapture(actual_url, page_file(actual_url), original_html, text_length, [], len(errors) - error_start, original_text)
                    try:
                        capture.rendered_image = page.screenshot(animations='disabled', caret='hide', timeout=4000)
                    except Exception:
                        self.limitations.add('A comparação visual de uma página ficou indisponível.')
                    if capture.javascript_errors:
                        self.limitations.add("Foram observados erros JavaScript na origem; parte da funcionalidade original pode estar indisponível.")
                    self.pages.setdefault(actual_url, capture)
                    links = self.discover_links(page)
                    states = {hashlib.sha256(page.evaluate(FINGERPRINT).encode()).hexdigest()}
                    done_actions = set()
                    for _ in range(self.limits.max_actions_per_page):
                        self.checkpoint()
                        if self.action_count >= self.limits.max_actions_total:
                            self.limitations.add('Foi atingido o limite de interações automáticas.'); break
                        candidates = page.evaluate(ACTION_CANDIDATES)
                        action = next((a for c in candidates if (a := safe_action(c)) and (a['selector'], a['kind']) not in done_actions), None)
                        if action is None: break
                        done_actions.add((action['selector'], action['kind']))
                        before = page.evaluate(FINGERPRINT)
                        try:
                            if not self.perform(page, action): continue
                            self.action_count += 1
                            self.settle(page)
                            self.discover_document_resources(page.content(), page.url)
                            after = page.evaluate(FINGERPRINT)
                            action['changed'] = before != after
                            capture.actions.append(action)
                            links.extend(self.discover_links(page))
                            if self.eligible_page(page.url) and page.url not in queued and depth < self.limits.max_depth:
                                queue.append((page.url, depth + 1)); queued.add(page.url)
                            state = hashlib.sha256(after.encode()).hexdigest()
                            if state in states and not action['changed']: continue
                            states.add(state)
                        except Exception:
                            self.limitations.add('Uma interação segura não pôde ser explorada na origem.')
                    # Native local validation is observed without submitting any form.
                    page.eval_on_selector_all('form', '(forms) => forms.map(f => f.checkValidity())')
                    if depth < self.limits.max_depth:
                        for link in links:
                            if self.eligible_page(link) and link not in queued:
                                queue.append((link, depth + 1)); queued.add(link)
                    elif links:
                        self.limitations.add('Foi atingido o limite de profundidade de navegação.')
                    self.emit('progress', {'pages': len(self.pages), 'files': len(self.store.items), 'bytes': self.total_bytes, 'seconds': int(time.monotonic() - self.started)})
                except CaptureCancelled: raise
                except CaptureFailure: raise
                except Exception:
                    self.limitations.add('Uma página não pôde ser capturada no tempo disponível.')
            if queue: self.limitations.add('Foi atingido o limite de páginas da captura especializada.')
        finally:
            try:
                if self.settings.cookies_text.strip() and not self.cancelled.is_set():
                    self.settings.cookie_session.update_browser(context.cookies())
            finally:
                context.close()
        if not self.pages:
            raise CaptureFailure('Nenhuma página pôde ser renderizada pelo sistema especializado.')

    def fetch_dependency(self, url, kind):
        self.checkpoint()
        url = canonical(url)
        if url in self.store.items or not self.allowed_resource(url): return
        if len(self.store.items) >= self.limits.max_resources: return
        request = Request(url, headers={'User-Agent': self.settings.user_agent})
        try:
            open_request = self.settings.cookie_session.open if self.settings.cookies_text.strip() else urlopen
            with open_request(request, timeout=12) as response:
                mime = response.headers.get_content_type()
                # Source maps are static compiler artifacts, not API payloads.
                if kind == 'sourcemap' and not urlsplit(url).path.lower().endswith('.map'): return
                if kind != 'sourcemap' and ('json' in mime or mime in {'text/html', 'application/xhtml+xml'}): return
                if not self.allowed_resource(response.url): return
                data = response.read(MAX_RESOURCE_BYTES + 1)
                if len(data) > MAX_RESOURCE_BYTES or self.total_bytes + len(data) > self.limits.max_total_bytes:
                    self.limitations.add('Um recurso foi mantido online por exceder o limite de captura.')
                    return
                if response.status == 206:
                    match = re.fullmatch(r'bytes 0-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                    if not match or int(match.group(1)) + 1 != int(match.group(2)) or len(data) != int(match.group(2)):
                        self.limitations.add('O servidor forneceu apenas parte de um recurso; o conteúdo incompleto não foi salvo.')
                        return
                if kind == 'sourcemap':
                    try:
                        source_map = json.loads(data)
                        if source_map.get('version') != 3 or not isinstance(source_map.get('sources'), list): return
                    except (ValueError, AttributeError): return
                self.store.put(response.url, kind, data, mime)
                self.total_bytes += len(data)
        except Exception:
            self.failed_static.add(url)
    def expand_dependencies(self, include_static_literals=False):
        seen = set()
        while True:
            pending = [resource for resource in self.store.items.values() if resource.url not in seen]
            if not pending: break
            for resource in pending:
                self.checkpoint()
                seen.add(resource.url)
                if resource.kind not in {'script', 'stylesheet'}: continue
                text = resource.data.decode('utf-8', errors='replace')
                if resource.kind == 'script':
                    for api in js_api_references(text):
                        for base in (self.entry.url, resource.url):
                            absolute = urlsplit(urljoin(base, api))
                            if absolute.scheme in {'http', 'https'}:
                                self.api_urls.add(absolute.scheme + '://' + absolute.netloc + absolute.path)
                    references, invalid = js_references(text)
                    if invalid:
                        self.limitations.add('Um script não pôde ser analisado integralmente; o original foi preservado.')
                    dependencies = [value for _, _, value in references if value.startswith(('.', '/', 'http://', 'https://'))]
                    # Observe real request types first: a .jpg literal used by
                    # fetch/XHR is still an API response and must never be saved.
                    if include_static_literals:
                        dependencies = list(dict.fromkeys(dependencies + js_asset_references(text)))
                else:
                    dependencies = css_references(text, resource.url)
                for dependency in dependencies:
                    absolute = urljoin(resource.url, dependency)
                    kind = resource_kind(absolute)
                    if kind: self.fetch_dependency(absolute, kind)
                match = re.search(r'[#@]\s*sourceMappingURL\s*=\s*([^\s*]+)', text)
                if match and not match.group(1).startswith('data:'):
                    map_url = urljoin(resource.url, match.group(1))
                    self.fetch_dependency(map_url, 'sourcemap')
                    source_map = self.store.items.get(canonical(map_url))
                    if source_map:
                        try:
                            mapping = json.loads(source_map.data)
                            for index, (name, content) in enumerate(zip(mapping.get('sources', []), mapping.get('sourcesContent', []))):
                                if not isinstance(content, str): continue
                                target = self.stage / 'originais/fontes' / hashlib.sha256(resource.url.encode()).hexdigest()[:12] / (str(index) + '-' + slug(Path(name).name))
                                target.parent.mkdir(parents=True, exist_ok=True)
                                target.write_text(content, encoding='utf-8')
                        except (ValueError, TypeError):
                            self.limitations.add('Um source map não pôde ser recuperado integralmente.')
    def adapt(self):
        for url, kind in self.document_resources.items():
            self.fetch_dependency(url, kind)
        self.expand_dependencies(include_static_literals=True)
        for resource in self.store.items.values():
            self.checkpoint()
            if resource.kind not in {'script', 'stylesheet'}: continue
            text = resource.data.decode('utf-8', errors='replace')
            if resource.kind == 'script':
                adapted, invalid = rewrite_js(text, resource.url, resource.path, self.store)
                if len(text) < 2 * 1024 * 1024 and len(text) > 1200 and len(text.splitlines()) < 5:
                    try:
                        import jsbeautifier
                        readable = jsbeautifier.beautify(text)
                        target = self.stage / 'originais/formatados' / Path(resource.path).name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(readable, encoding='utf-8')
                    except Exception:
                        self.limitations.add('Um bundle foi preservado sem formatação de consulta.')
            else:
                adapted = rewrite_css(text, resource.url, resource.path, self.store)
            if adapted != text:
                original = self.stage / 'originais' / resource.path
                original.parent.mkdir(parents=True, exist_ok=True)
                original.write_bytes(resource.data)
                (self.stage / resource.path).write_text(adapted, encoding='utf-8')
                self.store.transforms.append(resource.path)
        pages = {url: capture.path for url, capture in self.pages.items()}
        claimed = set()
        for capture in self.pages.values():
            if capture.path.lower() in claimed:
                stem = capture.path.rsplit('/index.html', 1)[0]
                capture.path = stem + '-' + hashlib.sha256(capture.url.encode()).hexdigest()[:10] + '/index.html'
            claimed.add(capture.path.lower())
        pages = {url: capture.path for url, capture in self.pages.items()}
        for capture in self.pages.values():
            target = self.stage / capture.path
            target.parent.mkdir(parents=True, exist_ok=True)
            # Keep the original bootstrap HTML. Rendered DOM was inspected in RAM;
            # persisting API-derived DOM as a substitute would freeze live data.
            target.write_text(rewrite_html(capture.original_html, capture.url, capture.path, self.store, pages), encoding='utf-8')
        config = {'version': 2, 'origin': self.entry.url, 'apis': sorted(url for url in self.api_urls if urlsplit(url).path not in {'', '/'}), 'resources': self.store.static_aliases(), 'pages': pages}
        runtime = (Path(__file__).resolve().parent / 'assets/framework-runtime.js').read_text(encoding='utf-8')
        runtime = runtime.replace('__SITECLONER_CONFIG__', json.dumps(config, ensure_ascii=True, separators=(',', ':')))
        target = self.stage / 'scripts/sitecloner-runtime.js'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(runtime, encoding='utf-8')
        first = next(iter(self.pages.values()))
        (self.stage / 'index.html').write_text('<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=' + html.escape(first.path, quote=True) + '"></head><body><a href="' + html.escape(first.path, quote=True) + '">Abrir site</a></body></html>', encoding='utf-8')
    def repair_missing(self, missing, server):
        """Repair only static files, from preserved originals or real origin URLs."""
        changed = False
        new_resources = False
        for url, info in list(missing.items())[:20]:
            kind, referrer = info
            if kind not in STATIC_KINDS: continue
            parsed = urlsplit(url)
            if origin(url) != origin(server.url): continue
            local_path = unquote_path(parsed.path).lstrip('/')
            known = next((item for item in self.store.items.values() if item.path == local_path), None)
            if known is not None and not (self.stage / known.path).is_file():
                data = known.data
                if known.kind == 'script':
                    adapted, _ = rewrite_js(data.decode('utf-8', errors='replace'), known.url, known.path, self.store)
                    data = adapted.encode('utf-8')
                elif known.kind == 'stylesheet':
                    data = rewrite_css(data.decode('utf-8', errors='replace'), known.url, known.path, self.store).encode('utf-8')
                target = self.stage / known.path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                changed = True
                self.repairs += 1
                continue
            candidates = []
            reference_path = unquote_path(urlsplit(referrer).path).lstrip('/') if referrer else ''
            importer = next((item for item in self.store.items.values() if item.path == reference_path), None)
            if importer:
                import posixpath
                dependency = posixpath.relpath(local_path, posixpath.dirname(reference_path) or '.')
                candidates.append(urljoin(importer.url, dependency))
            candidates.append(urljoin(self.entry.url, parsed.path + ('?' + parsed.query if parsed.query else '')))
            for candidate in candidates:
                previous = len(self.store.items)
                self.fetch_dependency(candidate, kind)
                if len(self.store.items) > previous:
                    new_resources = changed = True
                    self.repairs += 1
                    break
        if new_resources:
            self.adapt()
            from framework_server import load_routes
            server.routes, server.aliases = load_routes(self.stage)
        return changed

    def validate(self, browser):
        with PreviewServer(self.stage) as server:
            self.validation_origin = origin(server.url)
            context, page = self.context(browser, False)
            errors = []
            page.on('pageerror', lambda error: errors.append(type(error).__name__))
            missing = {}
            def missing_response(response):
                if response.status >= 400 and response.request.resource_type in STATIC_KINDS:
                    missing[response.url] = (response.request.resource_type, response.request.headers.get('referer', ''))
            page.on('response', missing_response)
            try:
                for capture in self.pages.values():
                    self.checkpoint()
                    self.emit('status', f'Validando cópia local {self.validated_pages + 1} de {len(self.pages)}…')
                    local_url = urljoin(server.url, capture.path)
                    successful = False
                    for attempt in range(self.limits.repair_attempts + 1):
                        missing.clear()
                        start_errors = len(errors)
                        try:
                            response = page.goto(local_url, wait_until='domcontentloaded', timeout=self.limits.navigation_ms)
                            self.settle(page)
                            text_length = len(page.locator('body').inner_text(timeout=3000).strip())
                            new_errors = len(errors) - start_errors
                            successful = bool(response and response.status < 400 and text_length > 0 and (capture.text_length == 0 or text_length >= min(30, capture.text_length // 2)) and new_errors <= capture.javascript_errors)
                            if successful: break
                            # Rebuild adaptations only from existing originals and mappings.
                            # Never manufacture API responses to repair a page.
                            if attempt < self.limits.repair_attempts:
                                self.repair_missing(missing, server)
                                target = self.stage / capture.path
                                target.write_text(rewrite_html(capture.original_html, capture.url, capture.path, self.store, {url:p.path for url,p in self.pages.items()}), encoding='utf-8')
                        except CaptureCancelled: raise
                        except CaptureFailure: raise
                        except Exception:
                            successful = False
                    if not successful:
                        self.limitations.add('Uma página local não passou na validação de conteúdo e JavaScript.'); continue
                    clone_text = page.locator('body').inner_text(timeout=3000).strip()
                    normalized_original = re.sub(r'\d+', '#', capture.rendered_text)
                    normalized_clone = re.sub(r'\d+', '#', clone_text)
                    similarity = SequenceMatcher(None, normalized_original, normalized_clone, autojunk=False).ratio()
                    if similarity < 0.65:
                        self.limitations.add('O conteúdo visível de uma página apresentou diferenças relevantes em relação à origem.')
                    if capture.rendered_image:
                        try:
                            from PIL import Image, ImageChops, ImageStat
                            original_image = Image.open(io.BytesIO(capture.rendered_image)).convert('RGB')
                            clone_image = Image.open(io.BytesIO(page.screenshot(animations='disabled', caret='hide', timeout=4000))).convert('RGB')
                            if clone_image.size != original_image.size:
                                self.limitations.add('A área renderizada de uma página mudou na cópia.')
                            else:
                                difference = ImageChops.difference(original_image, clone_image)
                                score = sum(ImageStat.Stat(difference).mean) / (3 * 255)
                                if score > 0.25:
                                    self.limitations.add('A aparência de uma página apresentou diferenças relevantes em relação à origem.')
                        except Exception:
                            self.limitations.add('A comparação visual local de uma página ficou indisponível.')
                    self.validated_pages += 1
                    for action_index, action in enumerate(capture.actions):
                        self.checkpoint()
                        before = page.evaluate(FINGERPRINT)
                        try:
                            if not self.perform(page, action):
                                self.limitations.add('Um controle observado na origem não foi encontrado na cópia.'); continue
                            self.settle(page)
                            for retry in range(self.limits.repair_attempts):
                                if not missing or not self.repair_missing(missing, server): break
                                missing.clear()
                                page.goto(local_url, wait_until='domcontentloaded', timeout=self.limits.navigation_ms)
                                self.settle(page)
                                for prior in capture.actions[:action_index + 1]:
                                    self.perform(page, prior)
                                    self.settle(page)
                            changed = before != page.evaluate(FINGERPRINT)
                            if action['changed'] and not changed:
                                self.limitations.add('Uma interação observada na origem não produziu mudança verificável na cópia.')
                            else:
                                self.validated_actions += 1
                        except Exception:
                            self.limitations.add('Uma interação não pôde ser validada na cópia local.')
                if missing:
                    self.limitations.add(f'{len(missing)} recursos estáticos apresentaram falhas durante a validação local.')
            finally:
                context.close()
                self.validation_origin = None
        if not self.validated_pages:
            raise CaptureFailure('A cópia especializada não passou na validação funcional. Será usado o clonador tradicional.')
    def write_diagnostics(self):
        lines = ['SITECLONER — VALIDAÇÃO DE FRAMEWORKS', '',
                 f'Páginas capturadas: {len(self.pages)}', f'Páginas validadas: {self.validated_pages}',
                 f'Interações exploradas: {self.action_count}', f'Interações validadas: {self.validated_actions}', f'Recursos corrigidos automaticamente: {self.repairs}',
                 f'Recursos estáticos únicos: {len(self.store.items)}', '',
                 'Nenhuma resposta de API foi salva, simulada ou substituída por dados locais.',
                 'As APIs continuam usando seus serviços originais e suas regras de autenticação e CORS.',
                 'O DOM renderizado, as imagens de comparação e os estados observados foram analisados somente em memória.',
                 'Os arquivos HTML mantêm o bootstrap original para que os dados continuem sendo buscados em tempo real.', '',
                 'LIMITES E LIMITAÇÕES']
        if self.failed_static:
            self.limitations.add(f'{len(self.failed_static)} recursos da origem não puderam ser recuperados.')
        if self.validated_pages < len(self.pages):
            self.limitations.add('A validação funcional foi parcial.')
        if self.limitations: lines.extend('- ' + value for value in sorted(self.limitations))
        else: lines.append('Nenhuma limitação foi observada nos cenários exercitados; isto não garante cobertura de todas as funcionalidades do site.')
        lines.extend(['', 'A automação usa limites de páginas, profundidade, interações, recursos e tempo.',
                      'Ações destrutivas, envios, compras e alterações de conta não são executados.',
                      'Formulários são inspecionados e validados localmente, sem envio.',
                      'Fluxos de autenticação, CAPTCHA, DRM, integrações privadas e recursos não alcançados podem continuar dependentes do serviço original.',
                      '', 'ADAPTAÇÕES EM RECURSOS ESTÁTICOS'])
        lines.extend(self.store.transforms or ['Nenhuma adaptação de conteúdo foi necessária.'])
        lines.extend(['', 'APIS OBSERVADAS — SOMENTE METADADOS'])
        lines.extend(f'{method} | {url} | HTTP {status}' for method, url, status in sorted(self.api_metadata))
        (self.stage / REPORT_NAME).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    def write_launcher(self):
        script = self.stage / 'visualizar-site.ps1'
        if getattr(sys, 'frozen', False):
            executable, extra = sys.executable, ''
        else:
            executable = str(Path(sys.executable).with_name('pythonw.exe')) if os.name == 'nt' else sys.executable
            extra = "'" + str(Path(__file__).resolve().parent / 'sitecloner.py').replace("'", "''") + "' "
        command = "& '" + executable.replace("'", "''") + "' " + extra + '--serve $PSScriptRoot\n'
        script.write_text(command, encoding='utf-8-sig')
        (self.stage / 'visualizar-site.cmd').write_text('@echo off\npowershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0visualizar-site.ps1"\n', encoding='utf-8')
    def run(self):
        from playwright.sync_api import sync_playwright
        if any(self.settings.folder.iterdir()):
            raise CaptureFailure('O download existente será retomado pelo clonador tradicional para preservar seus arquivos.')
        try:
            from framework_detector import detect_bundles
            bundles = detect_bundles(self.entry.html, self.entry.url)
            for url in bundles.scripts: self.fetch_dependency(url, 'script')
            for url in bundles.styles: self.fetch_dependency(url, 'stylesheet')
            self.expand_dependencies()
            with runtime_playwright() as playwright:
                browser = self.browser = start_browser(playwright)
                try:
                    self.capture_pages(browser)
                    self.emit('status', 'Adaptando recursos compartilhados…')
                    self.adapt()
                    self.validate(browser)
                finally:
                    browser.close()
                    self.browser = None
            self.write_diagnostics()
            self.write_launcher()
            write_report(self.stage, (path for path in self.stage.rglob("*") if path.is_file()))
            self.checkpoint()
            for item in self.stage.iterdir():
                target = self.settings.folder / item.name
                if target.exists():
                    raise CaptureFailure('O destino mudou durante a captura; os arquivos existentes foram preservados.')
            for item in self.stage.iterdir():
                shutil.move(str(item), str(self.settings.folder / item.name))
            self.published = True
            server = PreviewServer(self.settings.folder)
            return CaptureResult(server, self.validated_pages, self.validated_actions, len(self.limitations), not self.limitations)
        finally:
            if self.published and self.stage.exists(): self.stage.rmdir()
    def preserve_partial(self, folder):
        if self.stage.exists() and any(self.stage.iterdir()):
            target = Path(folder) / 'recursos-framework-preservados'
            if target.exists():
                target = target.with_name(target.name + '-' + str(time.time_ns()))
            shutil.copytree(self.stage, target)
    def close(self):
        if self.stage.exists():
            assert self.stage.name.startswith('.sitecloner-capture-') and self.stage.parent == self.settings.folder.parent
            shutil.rmtree(self.stage)

def unquote_path(value):
    from urllib.parse import unquote
    return unquote(value)