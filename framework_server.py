"""Loopback-only static preview. It never proxies or replays API responses."""
from __future__ import annotations
from functools import partial
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import posixpath
from pathlib import Path
import threading
from urllib.parse import quote, unquote, urlsplit

class OriginalURLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.original = None
    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == 'meta' and attrs.get('name') == 'sitecloner-original-url':
            self.original = attrs.get('content')

def load_routes(root):
    routes = {}
    for file in root.rglob('index.html'):
        parser = OriginalURLParser()
        parser.feed(file.read_text(encoding='utf-8', errors='replace'))
        if parser.original:
            parsed = urlsplit(parser.original)
            routes.setdefault((unquote(parsed.path) or '/', parsed.query), file.relative_to(root).as_posix())
    aliases = {}
    script = root / 'scripts/sitecloner-runtime.js'
    if script.is_file():
        text = script.read_text(encoding='utf-8')
        marker = '/*sitecloner-config*/'
        try:
            config, _ = json.JSONDecoder().raw_decode(text.split(marker, 1)[1].lstrip())
            for url, target in config.get('resources', {}).items():
                parsed = urlsplit(url)
                if parsed.netloc == urlsplit(config.get('origin', '')).netloc:
                    aliases[(unquote(parsed.path), parsed.query)] = target
        except (ValueError, IndexError):
            pass
    return routes, aliases

class PreviewServer:
    def __init__(self, folder):
        self.root = Path(folder).resolve()
        self.routes, self.aliases = load_routes(self.root)
        owner = self
        class Handler(SimpleHTTPRequestHandler):
            extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.wasm': 'application/wasm'}
            def translate_path(self, path):
                parsed = urlsplit(path)
                decoded = unquote(parsed.path)
                key = (decoded, parsed.query)
                relative = owner.aliases.get(key) or owner.routes.get(key)
                if relative is None:
                    relative = decoded.lstrip('/')
                target = (owner.root / relative).resolve()
                if not target.is_relative_to(owner.root):
                    return str(owner.root / '__invalid_path__')
                return str(target)
            def send_head(self):
                parsed = urlsplit(self.path)
                decoded = unquote(parsed.path)
                target = owner.aliases.get((decoded, parsed.query))
                if target and decoded.lstrip('/') != target:
                    location = posixpath.relpath(target, posixpath.dirname(decoded).lstrip('/') or '.')
                    self.send_response(302)
                    self.send_header('Location', quote(location, safe='/.-_') + ('?' + parsed.query if parsed.query else ''))
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return None
                return super().send_head()
            def end_headers(self):
                self.send_header('Cache-Control', 'no-store')
                super().end_headers()
            def log_message(self, *args): pass
            def do_POST(self):
                self.send_error(405, 'APIs must use their original online services')
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(self.root)))
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.httpd.server_port}/'
        self.closed = False
    def close(self):
        if not self.closed:
            self.closed = True
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=3)
    def __enter__(self): return self
    def __exit__(self, *_): self.close()

def serve_window(folder):
    """User-invoked preview: start HTTP automatically; never open a browser."""
    import tkinter as tk
    from tkinter import ttk, messagebox
    server = PreviewServer(folder)
    app = tk.Tk()
    app.title('SiteCloner — Visualização local')
    app.geometry('530x180')
    app.resizable(False, False)
    ttk.Label(app, text='Servidor local pronto. Abra este endereço no seu navegador:').pack(padx=20, pady=(20, 10))
    value = tk.StringVar(value=server.url)
    ttk.Entry(app, textvariable=value, state='readonly', width=65).pack(padx=20)
    def copy():
        app.clipboard_clear()
        app.clipboard_append(server.url)
    ttk.Button(app, text='Copiar endereço', command=copy).pack(pady=15)
    def close():
        server.close()
        app.destroy()
    app.protocol('WM_DELETE_WINDOW', close)
    try: app.mainloop()
    finally: server.close()