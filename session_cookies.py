"""One cookie input, normalized for the HTTP probe, browser and native engine."""
from dataclasses import dataclass, field
from http.cookiejar import Cookie, DefaultCookiePolicy, MozillaCookieJar
import ipaddress
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPCookieProcessor

MAX_COOKIE_BYTES = 2 * 1024 * 1024
_COOKIE_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")


@dataclass(frozen=True)
class SessionCookie:
    name: str
    value: str = field(repr=False)
    domain: str = ''
    path: str = '/'
    secure: bool = False
    http_only: bool = False
    same_site: str | None = None
    expires: int | None = None
    subdomains: bool = False

    def browser_value(self):
        result = dict(name=self.name, value=self.value,
                      domain=('.' if self.subdomains else '') + self.domain,
                      path=self.path, secure=self.secure, httpOnly=self.http_only)
        if self.expires is not None: result['expires'] = self.expires
        if self.same_site: result['sameSite'] = self.same_site
        return result


def _boolean(value, default=False):
    if value is None: return default
    if isinstance(value, bool): return value
    if value in (0, 1): return bool(value)
    if isinstance(value, str) and value.lower() in {'true', 'false'}:
        return value.lower() == 'true'
    raise ValueError('Um atributo dos cookies deve ser verdadeiro ou falso.')


def _expiry(value):
    if value in (None, '', -1, 0, '-1', '0'): return None
    try: number = float(value)
    except (TypeError, ValueError):
        raise ValueError('A validade dos cookies deve ser um timestamp numérico.') from None
    if not math.isfinite(number):
        raise ValueError('A validade de um cookie é inválida.')
    # Some JSON exporters use milliseconds instead of Unix seconds.
    if number > 100_000_000_000: number /= 1000
    return int(number) if number > 0 else None


def _domain(value):
    if not isinstance(value, str): raise ValueError('O domínio de um cookie é inválido.')
    value = value.lstrip('.').lower()
    try: value = value.encode('idna').decode('ascii')
    except UnicodeError: raise ValueError('O domínio de um cookie é inválido.') from None
    if not value or not re.fullmatch(r'[a-z0-9.-]+', value) or '..' in value or value.endswith('.'):
        raise ValueError('O domínio de um cookie é inválido.')
    return value


def _record(row, url):
    if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not isinstance(row.get('value'), str):
        raise ValueError('Cada cookie JSON precisa de name e value como texto.')
    name, value = row['name'], row['value']
    if not _COOKIE_NAME.fullmatch(name) or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError('Um cookie contém nome ou valor inválido.')
    if ';' in value:
        raise ValueError('Um valor de cookie não pode conter ponto e vírgula sem codificação.')
    target = urlsplit(row.get('url') or url)
    if target.scheme not in {'http', 'https'} or not target.hostname:
        raise ValueError('Informe o link do site para usar cookies sem domínio.')
    raw_domain = row.get('domain') or target.hostname
    domain = _domain(raw_domain)
    host_only = row.get('hostOnly')
    subdomains = not _boolean(host_only) if host_only is not None else raw_domain.startswith('.')
    try: ipaddress.ip_address(domain); subdomains = False
    except ValueError: pass
    path = row.get('path', '/') or '/'
    if not isinstance(path, str) or not path.startswith('/') or any(ord(char) < 32 for char in path):
        raise ValueError('O caminho de um cookie é inválido.')
    same_site = row.get('sameSite')
    if same_site is not None:
        same_site = {'strict':'Strict', 'lax':'Lax', 'none':'None', 'no_restriction':'None',
                     'unspecified':None, 'unspecified_samesite':None}.get(str(same_site).lower(), 'invalid')
        if same_site == 'invalid': raise ValueError('O atributo sameSite de um cookie é inválido.')
    expires = None if _boolean(row.get('session'), False) else _expiry(row.get('expires', row.get('expirationDate', row.get('expiry'))))
    return SessionCookie(name, value, domain, path,
                         _boolean(row.get('secure'), target.scheme == 'https'),
                         _boolean(row.get('httpOnly')), same_site, expires, subdomains)


def parse_cookies(text, url):
    if not isinstance(text, str): raise ValueError('O campo de cookies deve conter texto.')
    if len(text.encode('utf-8')) > MAX_COOKIE_BYTES:
        raise ValueError('O campo de cookies excede o limite de 2 MB.')
    text = text.lstrip('\ufeff').strip()
    if not text: return ()
    rows = []
    if text.startswith(('[', '{')):
        try: content = json.loads(text)
        except (ValueError, RecursionError): raise ValueError('O JSON dos cookies é inválido.') from None
        if isinstance(content, dict) and 'cookies' in content:
            content = content['cookies']
        elif isinstance(content, dict) and 'name' in content and 'value' in content:
            content = [content]
        elif isinstance(content, dict):
            content = [dict(name=name, value=value) for name, value in content.items()]
        if not isinstance(content, list): raise ValueError('O JSON deve conter uma lista ou um objeto de cookies.')
        rows = content
    else:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        netscape = any(line.startswith('# Netscape') or line.startswith('# HTTP Cookie') or line.count('\t') >= 6 for line in lines)
        if netscape:
            for line in lines:
                http_only = line.startswith('#HttpOnly_')
                if line.startswith('#') and not http_only: continue
                if http_only: line = line[len('#HttpOnly_'):]
                fields = line.split('\t')
                if len(fields) == 6: fields.append('')  # Empty final value lost by strip().
                if len(fields) != 7: raise ValueError('Uma linha Netscape deve conter sete campos separados por tabulação.')
                domain, subdomains, path, secure, expires, name, value = fields
                rows.append(dict(name=name, value=value, domain=domain, path=path,
                                 hostOnly=not _boolean(subdomains), secure=_boolean(secure),
                                 expires=expires, httpOnly=http_only))
        else:
            parts = []
            for line in lines:
                if line.lower().startswith('cookie:'): line = line.split(':', 1)[1].strip()
                if ':' in line.split('=', 1)[0]: raise ValueError('Cole somente o header Cookie, sem os demais cabeçalhos HTTP.')
                parts.extend(line.split(';'))
            for part in parts:
                part = part.strip()
                if not part: continue
                name, separator, value = part.partition('=')
                if not separator: raise ValueError('Use cookies no formato nome=valor, separados por ponto e vírgula.')
                rows.append(dict(name=name.strip(), value=value.strip()))
    result = {}
    for row in rows:
        cookie = _record(row, url)
        result[(cookie.domain, cookie.path, cookie.name)] = cookie
    return tuple(result.values())


def read_cookie_file(path):
    with Path(path).open('rb') as stream:
        data = stream.read(MAX_COOKIE_BYTES + 1)
    if len(data) > MAX_COOKIE_BYTES: raise ValueError('O arquivo de cookies excede o limite de 2 MB.')
    try:
        return data.decode('utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
    except UnicodeError:
        try: return data.decode('cp1252')
        except UnicodeError: raise ValueError('Não foi possível ler o texto do arquivo de cookies.') from None


class CookieSession:
    def __init__(self, text, url):
        self.url = url
        self.jar = MozillaCookieJar(policy=DefaultCookiePolicy(
            strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))
        self.opener = build_opener(HTTPCookieProcessor(self.jar))
        for cookie in parse_cookies(text, url): self._set(cookie)

    def _set(self, cookie):
        rest = {}
        if cookie.http_only: rest['HttpOnly'] = None
        if cookie.same_site: rest['SameSite'] = cookie.same_site
        domain = ('.' if cookie.subdomains else '') + cookie.domain
        self.jar.set_cookie(Cookie(0, cookie.name, cookie.value, None, False,
            domain, cookie.subdomains, cookie.subdomains, cookie.path, True,
            cookie.secure, cookie.expires, cookie.expires is None, None, None, rest, False))

    def records(self):
        self.jar.clear_expired_cookies()
        result = []
        for cookie in self.jar:
            attributes = {key.lower(): value for key, value in cookie._rest.items()}
            same_site = {'lax': 'Lax', 'strict': 'Strict', 'none': 'None'}.get(str(attributes.get('samesite')).lower())
            result.append(SessionCookie(cookie.name, cookie.value, cookie.domain.lstrip('.'),
                cookie.path, cookie.secure, 'httponly' in attributes, same_site,
                cookie.expires, cookie.domain_specified))
        return tuple(result)

    def open(self, request, timeout=20):
        return self.opener.open(request, timeout=timeout)

    def browser_cookies(self):
        return [cookie.browser_value() for cookie in self.records()]

    def update_browser(self, cookies):
        normalized = tuple(_record(cookie, self.url) for cookie in cookies)
        self.jar.clear()
        for cookie in normalized: self._set(cookie)

    def write_engine(self, target):
        lines = ['# Netscape HTTP Cookie File', '# SiteCloner session cookies']
        for cookie in self.records():
            # HttpOnly is enforced by the browser; the native crawler never
            # exposes cookies to JS, and older engines ignore #HttpOnly_ rows.
            lines.append('\t'.join(((('.' if cookie.subdomains else '') + cookie.domain),
                str(cookie.subdomains).upper(), cookie.path, str(cookie.secure).upper(),
                str(cookie.expires or 0), cookie.name, cookie.value)))
        Path(target).write_text('\n'.join(lines) + '\n', encoding='utf-8')