"""Resource mapping and syntax-aware adaptation for the opt-in browser backend."""
from __future__ import annotations
import ast
import hashlib
import html
from html.parser import HTMLParser
import json
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urldefrag, urljoin, urlsplit, urlunsplit

MAX_RESOURCE_BYTES = 32 * 1024 * 1024
STATIC_KINDS = {'script', 'stylesheet', 'image', 'font', 'media'}
API_KINDS = {'fetch', 'xhr', 'eventsource', 'websocket'}

STATIC_SUFFIXES = {
    '.js': 'script', '.mjs': 'script', '.css': 'stylesheet',
    **dict.fromkeys(('.png', '.jpg', '.jpeg', '.svg', '.webp', '.gif', '.ico', '.avif', '.bmp', '.apng'), 'image'),
    **dict.fromkeys(('.woff', '.woff2', '.ttf', '.otf'), 'font'),
    **dict.fromkeys(('.mp4', '.webm', '.mp3', '.ogg', '.wav'), 'media'),
}

def resource_kind(url):
    if is_api_url(url): return None
    return STATIC_SUFFIXES.get(Path(urlsplit(url).path).suffix.lower())

def origin(url):
    parsed = urlsplit(url)
    return parsed.scheme.lower(), (parsed.hostname or '').lower(), parsed.port or (443 if parsed.scheme in {'https', 'wss'} else 80)

def is_api_url(url):
    path = '/' + unquote(urlsplit(url).path).lower().lstrip('/')
    return bool(re.search(r'/(?:api|apis|graphql|rpc|rest)(?:/|$)', path))

def canonical(url):
    return urldefrag(url)[0]

def slug(value):
    value = re.sub(r'[^A-Za-z0-9._-]+', '-', unquote(value)).strip(' .-')[:90] or 'pagina'
    if value.lower().split('.')[0] in {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))}:
        value = '_' + value
    return value

def page_file(url):
    parsed = urlsplit(url)
    segments = [slug(part) for part in parsed.path.split('/') if part]
    if segments and re.fullmatch(r'index\.(html?|xhtml)', segments[-1], re.I):
        segments.pop()
    elif segments and re.search(r'\.(html?|xhtml)$', segments[-1], re.I):
        segments[-1] = segments[-1].rsplit('.', 1)[0]
    if not segments:
        segments = ['home']
    if parsed.query or parsed.fragment:
        segments[-1] += '-' + hashlib.sha256((parsed.query + '#' + parsed.fragment).encode()).hexdigest()[:10]
    return '/'.join(segments) + '/index.html'

def relative_path(target, current):
    return posixpath.relpath(target, posixpath.dirname(current) or '.')

@dataclass
class Resource:
    url: str
    kind: str
    path: str
    data: bytes
    mime: str

class ResourceStore:
    def __init__(self, root):
        self.root = Path(root)
        self.items = {}
        self.api_urls = set()
        self.claimed = {"scripts/sitecloner-runtime.js": ("reserved", "runtime", "local")}
        self.transforms = []
    def put(self, url, kind, data, mime=''):
        url = canonical(url)
        if url in self.items:
            return self.items[url]
        if kind in API_KINDS or is_api_url(url) or kind not in STATIC_KINDS | {'sourcemap'} or (kind != 'sourcemap' and 'json' in mime.lower()):
            raise ValueError('API responses cannot enter the resource store')
        if len(data) > MAX_RESOURCE_BYTES:
            raise ValueError('Recurso excede o limite de tamanho')
        folder = {'script': 'scripts', 'stylesheet': 'styles', 'image': 'assets/images', 'font': 'assets/fonts', 'media': 'assets/media', 'sourcemap': 'originais/maps'}[kind]
        basename = slug(Path(urlsplit(url).path).name or 'recurso')
        if '.' not in basename:
            basename += {'script': '.js', 'stylesheet': '.css', 'image': '.img', 'font': '.font', 'media': '.bin', 'sourcemap': '.map'}[kind]
        candidate = folder + '/' + basename
        signature = hashlib.sha256(data).hexdigest()
        # Same name with different bytes or a different dependency base is never overwritten.
        semantic_key = (signature, kind, urljoin(url, '.'))
        if candidate.lower() in self.claimed and self.claimed[candidate.lower()] != semantic_key:
            name = Path(basename)
            candidate = folder + '/' + name.stem + '-' + hashlib.sha256(url.encode()).hexdigest()[:12] + name.suffix
        self.claimed[candidate.lower()] = semantic_key
        resource = Resource(url, kind, candidate, data, mime)
        self.items[url] = resource
        target = self.root / candidate
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return resource
    def reference(self, value, base, current, pages=None, navigation=False):
        if not value or value.startswith(('data:', 'blob:', 'javascript:', 'mailto:', 'tel:')):
            return value
        absolute = urljoin(base, value)
        if navigation and pages and absolute in pages:
            return relative_path(pages[absolute], current)
        resource = self.items.get(canonical(absolute))
        if resource:
            parsed = urlsplit(absolute)
            return relative_path(resource.path, current) + ('?' + parsed.query if parsed.query else '') + ('#' + parsed.fragment if parsed.fragment else '')
        if navigation and value.startswith('#'):
            return value
        return absolute
    def static_aliases(self):
        return {url: item.path for url, item in self.items.items() if item.kind != 'sourcemap'}

CSS_URL = re.compile(r'url\(\s*(?P<q>[\'\"]?)(?P<url>[^\)\'\"]+)(?P=q)\s*\)', re.I)
CSS_IMPORT = re.compile(r'(@import\s+)([\'\"])([^\'\"]+)(\2)', re.I)

def css_references(text, base):
    values = [match.group('url').strip() for match in CSS_URL.finditer(text)]
    values += [match.group(3) for match in CSS_IMPORT.finditer(text)]
    return [urljoin(base, value) for value in values if not value.startswith(('data:', 'blob:', '#'))]

def rewrite_css(text, base, current, store):
    def replacement(match):
        value = match.group('url').strip()
        if value.startswith('#'):
            return match.group(0)
        target = store.reference(value, base, current)
        return 'url(' + json.dumps(target, ensure_ascii=False) + ')'
    text = CSS_URL.sub(replacement, text)
    return CSS_IMPORT.sub(lambda match: match.group(1) + match.group(2) + store.reference(match.group(3), base, current) + match.group(4), text)

def js_references(text):
    """Return real import/export/URL literals with byte ranges, never regex code matches."""
    from tree_sitter import Language, Parser
    import tree_sitter_javascript
    data = text.encode('utf-8')
    tree = Parser(Language(tree_sitter_javascript.language())).parse(data)
    result = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.children))
        if node.type not in {'string', 'template_string'}:
            continue
        raw = data[node.start_byte:node.end_byte].decode('utf-8')
        if node.type == 'template_string':
            if '${' in raw:
                continue
            value = raw[1:-1]
        else:
            try:
                value = ast.literal_eval(raw)
            except (ValueError, SyntaxError):
                continue
        parent = node.parent
        grandparent = parent.parent if parent else None
        import_literal = parent and parent.type in {'import_statement', 'export_statement'} and parent.child_by_field_name('source') == node
        call_literal = False
        if parent and parent.type == 'arguments' and grandparent and grandparent.type in {'call_expression', 'new_expression'}:
            function = grandparent.child_by_field_name('function') or grandparent.child_by_field_name('constructor')
            function_text = data[function.start_byte:function.end_byte].decode('utf-8') if function else ''
            call_literal = function_text in {'import', 'URL', 'Worker', 'SharedWorker', 'importScripts'} and parent.named_children and parent.named_children[0] == node
        if import_literal or call_literal:
            result.append((node.start_byte, node.end_byte, value))
    return result, tree.root_node.has_error


def js_asset_references(text):
    """Discover literal static paths even when no browser request was made.

    Keep ordinary strings unchanged: their runtime base may be the document,
    rather than the module. The runtime and preview aliases resolve local files.
    """
    from tree_sitter import Language, Parser
    import tree_sitter_javascript
    data = text.encode('utf-8')
    tree = Parser(Language(tree_sitter_javascript.language())).parse(data)
    result = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.type not in {'string', 'template_string'}: continue
        raw = data[node.start_byte:node.end_byte].decode('utf-8')
        if node.type == 'template_string':
            if any(child.type == 'template_substitution' for child in node.children): continue
            value = raw[1:-1]
        else:
            try: value = ast.literal_eval(raw)
            except (ValueError, SyntaxError): continue
        if not isinstance(value, str): continue
        value = value.replace(r'\/', '/')
        if value.startswith(('./', '../', '/', 'http://', 'https://', 'assets/')) and resource_kind(value):
            result.add(value)
    return sorted(result)


def srcset_references(value):
    # URL tokens may contain commas (notably data: images). Descriptors are
    # separated by whitespace; only commas outside parentheses end a candidate.
    position = 0
    while position < len(value):
        while position < len(value) and (value[position].isspace() or value[position] == ','): position += 1
        start = position
        while position < len(value) and not value[position].isspace(): position += 1
        token = value[start:position]
        if not token: break
        yield token.rstrip(',')
        if token.endswith(','): continue
        parentheses = 0
        while position < len(value):
            char = value[position]
            position += 1
            if char == '(': parentheses += 1
            elif char == ')': parentheses = max(0, parentheses - 1)
            elif char == ',' and not parentheses: break


class HTMLResourceParser(HTMLParser):
    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.have_base = base, False
        self.references = []
        self.in_style = False
    def handle_starttag(self, tag, attributes):
        attrs = dict(reversed(attributes))
        if tag == 'base' and attrs.get('href') and not self.have_base:
            self.base = urljoin(self.base, attrs['href'])
            self.have_base = True
        self.in_style = tag == 'style'
        if tag in {'img', 'source', 'video', 'audio', 'script', 'image', 'input'}:
            kind = 'script' if tag == 'script' else 'media' if tag in {'video', 'audio'} else 'image'
            for name in ('src', 'data-src', 'data-original'):
                if attrs.get(name): self.references.append((attrs[name], kind))
            if attrs.get('poster'): self.references.append((attrs['poster'], 'image'))
            if tag == 'image':
                for name in ('href', 'xlink:href'):
                    if attrs.get(name): self.references.append((attrs[name], 'image'))
            for name in ('srcset', 'data-srcset'):
                if attrs.get(name): self.references.extend((value, 'image') for value in srcset_references(attrs[name]))
        if tag == 'link':
            if attrs.get('href'):
                kind = 'stylesheet' if 'stylesheet' in (attrs.get('rel') or '').lower().split() else resource_kind(attrs['href'])
                if kind: self.references.append((attrs['href'], kind))
            if attrs.get('imagesrcset'):
                self.references.extend((value, 'image') for value in srcset_references(attrs['imagesrcset']))
        if attrs.get('style'): self.css(attrs['style'])
    handle_startendtag = handle_starttag
    def handle_endtag(self, tag):
        if tag == 'style': self.in_style = False
    def handle_data(self, data):
        if self.in_style: self.css(data)
    def css(self, text):
        for value in css_references(text, ''):
            kind = resource_kind(value)
            if kind: self.references.append((value, kind))


def html_resource_references(text, base):
    parser = HTMLResourceParser(base)
    parser.feed(text)
    references = {}
    for value, kind in parser.references:
        absolute = canonical(urljoin(parser.base, value))
        if urlsplit(absolute).scheme in {'http', 'https'} and not is_api_url(absolute):
            references.setdefault(absolute, kind)
    return list(references.items())

def rewrite_js(text, base, current, store):
    references, invalid = js_references(text)
    if invalid:
        return text, True
    data = text.encode('utf-8')
    for start, end, value in sorted(references, reverse=True):
        # Bare package imports cannot be resolved by guessing a URL.
        if not value.startswith(('./', '../', '/', 'http://', 'https://')):
            continue
        original_target = urljoin(base, value)
        absolute = canonical(original_target)
        parsed = urlsplit(absolute)
        endpoint = parsed.scheme + '://' + parsed.netloc + parsed.path
        if is_api_url(absolute) or endpoint in store.api_urls:
            # Module-relative API addresses must remain based on the original
            # module URL after bundles move into a shared local directory.
            data = data[:start] + json.dumps(original_target, ensure_ascii=False).encode('utf-8') + data[end:]
            continue
        if absolute not in store.items:
            continue
        target = store.reference(value, base, current)
        if not target.startswith(('.', '/')):
            target = './' + target
        data = data[:start] + json.dumps(target, ensure_ascii=False).encode('utf-8') + data[end:]
    return data.decode('utf-8'), False

class HTMLRewriter(HTMLParser):
    def __init__(self, original, current, store, pages):
        super().__init__(convert_charrefs=False)
        self.base = original
        self.original = original
        self.current = current
        self.store = store
        self.pages = pages
        self.parts = []
        self.injected = False
        self.data_tag = None
    def bootstrap(self):
        if self.injected:
            return ''
        self.injected = True
        return ('<meta name="sitecloner-original-url" content="' + html.escape(self.original, quote=True) + '">'
                '<script src="' + relative_path('scripts/sitecloner-runtime.js', self.current) + '"></script>')
    def handle_starttag(self, tag, attributes):
        if tag == 'base':
            for name, value in attributes:
                if name == 'href' and value:
                    self.base = urljoin(self.base, value)
            return
        attrs = []
        for key, value in attributes:
            if value is not None:
                if key in {'src', 'href', 'poster'} and tag not in {'form'}:
                    value = self.store.reference(value, self.base, self.current, self.pages, navigation=tag == 'a')
                elif key == 'action' and tag == 'form':
                    value = urljoin(self.base, value)
                elif key == 'srcset' and 'data:' not in value:
                    chunks = []
                    for chunk in value.split(','):
                        fields = chunk.strip().split()
                        if fields:
                            fields[0] = self.store.reference(fields[0], self.base, self.current)
                            chunks.append(' '.join(fields))
                    value = ', '.join(chunks)
                elif key == 'style':
                    value = rewrite_css(value, self.base, self.current, self.store)
            # Runtime adaptation makes existing integrity hashes invalid only for modified assets.
            if key == 'integrity' and any(k in {'src', 'href'} and canonical(urljoin(self.base, v or '')) in self.store.items for k, v in attributes):
                continue
            attrs.append(key if value is None else key + '="' + html.escape(value, quote=True) + '"')
        self.parts.append('<' + tag + (' ' + ' '.join(attrs) if attrs else '') + '>')
        if tag == 'head':
            self.parts.append(self.bootstrap())
        if tag in {'style', 'script'}:
            self.data_tag = tag
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.parts and self.parts[-1].endswith('>'):
            self.parts[-1] = self.parts[-1][:-1] + '/>'
    def handle_endtag(self, tag):
        if tag == self.data_tag: self.data_tag = None
        self.parts.append('</' + tag + '>')
    def handle_data(self, data):
        if self.data_tag == 'style': data = rewrite_css(data, self.base, self.current, self.store)
        elif self.data_tag == 'script': data, _ = rewrite_js(data, self.base, self.current, self.store)
        self.parts.append(data)
    def handle_entityref(self, name): self.parts.append('&' + name + ';')
    def handle_charref(self, name): self.parts.append('&#' + name + ';')
    def handle_comment(self, data): self.parts.append('<!--' + data + '-->')
    def handle_decl(self, data): self.parts.append('<!' + data + '>')
    def handle_pi(self, data): self.parts.append('<?' + data + '>')
    def result(self):
        text = ''.join(self.parts)
        return text if self.injected else self.bootstrap() + text

def rewrite_html(text, original, current, store, pages):
    parser = HTMLRewriter(original, current, store, pages)
    parser.feed(text)
    return parser.result()

def js_api_references(text):
    """Identify literal API endpoints for fallback exclusions; never fetch them."""
    from tree_sitter import Language, Parser
    import tree_sitter_javascript
    data = text.encode('utf-8')
    tree = Parser(Language(tree_sitter_javascript.language())).parse(data)
    result = set()
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.type == 'string':
            try:
                value = ast.literal_eval(data[node.start_byte:node.end_byte].decode('utf-8'))
                if isinstance(value, str) and value.startswith(('/', './', '../', 'http://', 'https://', 'api/', 'graphql/', 'rpc/', 'rest/')) and is_api_url(value):
                    result.add(value)
            except (ValueError, SyntaxError): pass
        if node.type not in {'call_expression', 'new_expression'}: continue
        function = node.child_by_field_name('function') or node.child_by_field_name('constructor')
        arguments = node.child_by_field_name('arguments')
        if function is None or arguments is None: continue
        name = data[function.start_byte:function.end_byte].decode('utf-8')
        index = 1 if name.endswith('.open') else 0
        api_call = name in {'fetch', 'window.fetch', 'EventSource', 'WebSocket', 'navigator.sendBeacon'} or name.startswith('axios.') or name.endswith('.open')
        if not api_call or len(arguments.named_children) <= index: continue
        argument = arguments.named_children[index]
        if argument.type != 'string': continue
        try:
            value = ast.literal_eval(data[argument.start_byte:argument.end_byte].decode('utf-8'))
            if isinstance(value, str): result.add(value)
        except (ValueError, SyntaxError): pass
    return result
