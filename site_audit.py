"""Read-only static audit of downloaded HTML and JavaScript; never executes a site."""
from __future__ import annotations

import bisect
import codecs
import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from tree_sitter import Language, Parser
import tree_sitter_javascript

REPORT_NAME = "SITECLONER-links-e-redirecionamentos.txt"
HTML_EXTENSIONS = {".html", ".htm", ".xhtml"}
JS_EXTENSIONS = {".js", ".mjs", ".cjs"}
FUNCTION_TYPES = {"function_declaration", "function_expression", "arrow_function",
                  "generator_function_declaration", "generator_function", "method_definition"}
LOCATIONS = {"location", "window.location", "document.location", "self.location",
             "top.location", "parent.location", "globalThis.location"}
HREF_LOCATIONS = {p + ".href" for p in LOCATIONS}
METHOD_LOCATIONS = {p + "." + method for p in LOCATIONS for method in ("assign", "replace")}
ATTR = re.compile(r'''([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?''')
ENTITY = re.compile(r"&(?:#(?:x[0-9a-fA-F]+|[0-9]+)|[a-zA-Z][a-zA-Z0-9]+);?")


@dataclass(frozen=True)
class Finding:
    file: str
    line: int
    column: int
    kind: str
    code: str
    detail: str = ""


@dataclass
class Unit:
    key: str
    file: str
    source: str
    origin: int = 0
    original: str | None = None
    origins: list[int] | None = None
    data: bytes = field(init=False)
    newlines: list[int] = field(init=False)
    multibyte_ends: list[int] = field(init=False)
    multibyte_extras: list[int] = field(init=False)
    tree: object = None
    scope: object = None

    def __post_init__(self):
        self.data = self.source.encode("utf-8")
        self.newlines = [i for i, c in enumerate(self.original or self.source) if c == "\n"]
        self.multibyte_ends, self.multibyte_extras = [], []
        byte_offset = extra = 0
        for character in self.source:
            width = len(character.encode("utf-8"))
            byte_offset += width
            if width > 1:
                extra += width - 1
                self.multibyte_ends.append(byte_offset)
                self.multibyte_extras.append(extra)

    def position(self, offset):
        index = bisect.bisect_right(self.multibyte_ends, offset)
        chars = offset - (self.multibyte_extras[index - 1] if index else 0)
        if self.origins is not None:
            absolute = self.origins[min(chars, len(self.origins) - 1)] if self.origins else self.origin
        else:
            absolute = self.origin + chars
        row = bisect.bisect_left(self.newlines, absolute)
        previous = self.newlines[row - 1] if row else -1
        return row + 1, absolute - previous

    def text(self, node):
        return self.data[node.start_byte:node.end_byte].decode("utf-8", errors="replace")

    def finding(self, node, kind, detail=""):
        line, column = self.position(node.start_byte)
        code = " ".join(self.text(node).split())
        if len(code) > 240:
            code = code[:237] + "..."
        return Finding(self.file, line, column, kind, code, detail)


def decode_source(path):
    raw = path.read_bytes()
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig")
    head = raw[:4096].decode("ascii", errors="ignore")
    match = re.search(r'''(?:charset\s*=\s*["']?\s*|encoding\s*=\s*["'])([\w.-]+)''', head, re.I)
    if match:
        try:
            return raw.decode(match[1])
        except (LookupError, UnicodeError):
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeError:
        return raw.decode("cp1252", errors="replace")


def nonrelative(value):
    value = value.strip()
    if value.startswith("//"):
        return "endereço sem protocolo (//)"
    if value.startswith("/"):
        return "caminho a partir da raiz (/)"
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", value):
        return "URL absoluta ou protocolo"
    return ""


def decoded_attribute(value, origin):
    # Keep exact source positions even when HTML entities contain newlines.
    chunks, positions, cursor = [], [], 0
    for match in ENTITY.finditer(value):
        plain = value[cursor:match.start()]
        chunks.append(plain)
        positions.extend(range(origin + cursor, origin + match.start()))
        decoded = html.unescape(match[0])
        chunks.append(decoded)
        positions.extend([origin + match.start()] * len(decoded))
        cursor = match.end()
    chunks.append(value[cursor:])
    positions.extend(range(origin + cursor, origin + len(value)))
    return "".join(chunks), positions


class Document(HTMLParser):
    def __init__(self, file, source):
        super().__init__(convert_charrefs=False)
        self.file, self.source = file, source
        self.starts = [0] + [i + 1 for i, c in enumerate(source) if c == "\n"]
        self.units, self.findings, self.scripts = [], [], []
        self.script_start = None
        self.script_type = ""

    def source_offset(self):
        row, column = self.getpos()
        return self.starts[row - 1] + column

    def add_unit(self, code, origin, positions=None):
        unit = Unit(f"{self.file}#{len(self.units)}", self.file, code, origin, self.source, positions)
        self.units.append(unit)

    def handle_starttag(self, tag, attrs):
        raw, start = self.get_starttag_text(), self.source_offset()
        begin = re.match(r"<[^\s/>]+", raw).end()
        values = {}
        for match in ATTR.finditer(raw, begin):
            name = match[1].lower()
            group = next((i for i in (2, 3, 4) if match[i] is not None), None)
            if group is None:
                continue
            origin = start + match.start(group)
            value, positions = decoded_attribute(match[group], origin)
            values[name] = (value, origin)
            if tag == "a" and name == "href" and nonrelative(value):
                row = bisect.bisect_right(self.starts, origin)
                self.findings.append(Finding(self.file, row, origin - self.starts[row - 1] + 1,
                                             "LINK <a>", value, nonrelative(value)))
            if name.startswith("on"):
                self.add_unit(value, origin, positions)
            elif name in {"href", "action"} and re.match(r"^\s*javascript:", value, re.I):
                prefix = re.match(r"^\s*javascript:", value, re.I).end()
                self.add_unit(value[prefix:], origin, positions[prefix:])
        if tag == "script":
            self.script_type = values.get("type", ("", 0))[0].lower().strip()
            self.script_start = start + len(raw)
            if "src" in values:
                self.scripts.append(values["src"][0])
        if tag == "meta" and values.get("http-equiv", ("", 0))[0].lower() == "refresh":
            content, origin = values.get("content", ("", start))
            if re.search(r"(?:^|;)\s*url\s*=", content, re.I):
                row = bisect.bisect_right(self.starts, origin)
                self.findings.append(Finding(self.file, row, origin - self.starts[row - 1] + 1,
                                             "REDIRECT META", content))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag == "script":
            self.script_start = None

    def handle_endtag(self, tag):
        if tag == "script" and self.script_start is not None:
            if self.script_type in {"", "module", "text/javascript", "application/javascript",
                                     "text/ecmascript", "application/ecmascript"}:
                self.add_unit(self.source[self.script_start:self.source_offset()], self.script_start)
            self.script_start = None

    def finish(self):
        self.feed(self.source)
        self.close()
        if self.script_start is not None and self.script_type in {"", "module", "text/javascript", "application/javascript"}:
            self.add_unit(self.source[self.script_start:], self.script_start)


@dataclass
class Scope:
    unit: Unit
    parent: object = None
    owner: int | None = None
    bindings: dict[str, set[int]] = field(default_factory=dict)


@dataclass
class Function:
    name: str
    site: Finding
    witness: list[str] = field(default_factory=list)


@dataclass
class Call:
    unit: Unit
    node: object
    scope: Scope
    name: str
    target: int | None = None
    resolved: set[int] = field(default_factory=set)


def static_path(node, unit):
    if node is None:
        return ""
    if node.type in {"identifier", "property_identifier", "this"}:
        return unit.text(node)
    if node.type == "parenthesized_expression" and node.named_children:
        return static_path(node.named_children[0], unit)
    if node.type in {"member_expression", "subscript_expression"}:
        base = static_path(node.child_by_field_name("object"), unit)
        prop = node.child_by_field_name("property") or node.child_by_field_name("index")
        if prop is None:
            return ""
        if prop.type == "string":
            name = unit.text(prop)[1:-1]
            if "\\" in name:
                return ""
        else:
            name = static_path(prop, unit) if node.type == "member_expression" else ""
        return f"{base}.{name}" if base and name else ""
    return ""


def object_name(node, unit):
    parent = node.parent
    if parent is None:
        return ""
    if parent.type == "variable_declarator":
        return static_path(parent.child_by_field_name("name"), unit)
    if parent.type == "assignment_expression":
        return static_path(parent.child_by_field_name("left"), unit)
    if parent.type == "pair":
        base = object_name(parent.parent, unit)
        key = static_path(parent.child_by_field_name("key"), unit)
        return f"{base}.{key}" if base and key else ""
    return ""


def function_name(node, unit):
    if node.type in {"function_declaration", "generator_function_declaration"}:
        return static_path(node.child_by_field_name("name"), unit)
    parent = node.parent
    if node.type == "method_definition" and parent and parent.type == "object":
        base = object_name(parent, unit)
        key = static_path(node.child_by_field_name("name"), unit)
        return f"{base}.{key}" if base and key else ""
    if parent and parent.type in {"variable_declarator", "assignment_expression"}:
        field = "name" if parent.type == "variable_declarator" else "left"
        return static_path(parent.child_by_field_name(field), unit)
    if parent and parent.type == "pair":
        base = object_name(parent.parent, unit)
        key = static_path(parent.child_by_field_name("key"), unit)
        return f"{base}.{key}" if base and key else ""
    return ""


class Analyzer:
    def __init__(self, units, peers):
        self.units, self.peers = units, peers
        self.functions, self.calls, self.findings, self.warnings = [], [], [], []
        self.node_functions = {}

    def collect(self):
        parser = Parser(Language(tree_sitter_javascript.language()))
        for unit in self.units:
            unit.tree = parser.parse(unit.data)
            unit.scope = Scope(unit)
            if unit.tree.root_node.has_error:
                self.warnings.append(f"{unit.file}: JavaScript com trechos não interpretados; análise pode ser parcial.")
            # Iterative walk also handles large minified programs without Python recursion.
            stack = [(unit.tree.root_node, unit.scope)]
            while stack:
                node, scope = stack.pop()
                if node.type in FUNCTION_TYPES:
                    name = function_name(node, unit)
                    ident = len(self.functions)
                    site = unit.finding(node, "FUNÇÃO")
                    self.functions.append(Function(name or "função anônima", site))
                    self.node_functions[(unit.key, node.id)] = ident
                    if name:
                        binding_scope = scope
                        if (node.parent and node.parent.type == "variable_declarator"
                                and node.parent.parent.type == "variable_declaration"):
                            while binding_scope.parent and binding_scope.parent.owner == binding_scope.owner:
                                binding_scope = binding_scope.parent
                        binding_scope.bindings.setdefault(name, set()).add(ident)
                    scope = Scope(unit, scope, ident)
                    internal = static_path(node.child_by_field_name("name"), unit)
                    if internal:
                        scope.bindings[internal] = {ident}
                    params = node.child_by_field_name("parameters") or node.child_by_field_name("parameter")
                    if params:
                        pending = [params]
                        while pending:
                            parameter = pending.pop()
                            if parameter.type == "identifier":
                                scope.bindings.setdefault(unit.text(parameter), set())
                            else:
                                pending.extend(parameter.named_children)
                elif node.type in {"statement_block", "catch_clause"}:
                    scope = Scope(unit, scope, scope.owner)
                    parameter = node.child_by_field_name("parameter")
                    if parameter and parameter.type == "identifier":
                        scope.bindings.setdefault(unit.text(parameter), set())
                if node.type == "variable_declarator":
                    name = static_path(node.child_by_field_name("name"), unit)
                    if name:
                        binding_scope = scope
                        if node.parent.type == "variable_declaration":
                            while binding_scope.parent and binding_scope.parent.owner == binding_scope.owner:
                                binding_scope = binding_scope.parent
                        binding_scope.bindings.setdefault(name, set())
                if node.type in {"assignment_expression", "augmented_assignment_expression"}:
                    left = static_path(node.child_by_field_name("left"), unit)
                    if left in LOCATIONS or left in HREF_LOCATIONS:
                        finding = unit.finding(node, "REDIRECT JS")
                        self.record_redirect(finding, scope.owner)
                if node.type == "call_expression":
                    callee = node.child_by_field_name("function")
                    name = static_path(callee, unit)
                    if name in METHOD_LOCATIONS:
                        self.record_redirect(unit.finding(node, "REDIRECT JS"), scope.owner)
                    else:
                        # IIFEs are linked after all function nodes have been visited.
                        while callee is not None and callee.type == "parenthesized_expression" and callee.named_children:
                            callee = callee.named_children[0]
                        call = Call(unit, node, scope, name)
                        call.callee = callee
                        self.calls.append(call)
                stack.extend((child, scope) for child in reversed(node.named_children))

    def record_redirect(self, finding, owner):
        self.findings.append(finding)
        if owner is not None and not self.functions[owner].witness:
            self.functions[owner].witness = [f"Arquivo: {finding.file} | Linha: {finding.line} ({finding.code})"]

    def resolve(self, call):
        if call.callee is not None:
            direct = self.node_functions.get((call.unit.key, call.callee.id))
            if direct is not None:
                return {direct}
        if not call.name:
            return set()
        scope = call.scope
        while scope:
            if call.name in scope.bindings:
                matches = scope.bindings[call.name]
                if len(matches) > 1:
                    row, _ = call.unit.position(call.node.start_byte)
                    self.warnings.append(f"Arquivo: {call.unit.file} | Linha: {row} | chamada {call.name} com definições ambíguas.")
                    return set()
                return matches
            if call.name.split(".")[0] in scope.bindings:
                return set()
            scope = scope.parent
        matches = set()
        for unit in self.peers.get(call.unit.key, []):
            matches.update(unit.scope.bindings.get(call.name, set()))
        # Multiple same-name definitions are ambiguous; do not guess which runs.
        if len(matches) > 1:
            row, _ = call.unit.position(call.node.start_byte)
            self.warnings.append(f"Arquivo: {call.unit.file} | Linha: {row} | chamada {call.name} com definições ambíguas.")
            return set()
        return matches

    def run(self):
        self.collect()
        edges = []
        for call in self.calls:
            call.resolved = self.resolve(call)
            if call.scope.owner is not None:
                edges.extend((call.scope.owner, target) for target in call.resolved)
        # Fixed point tracks wrappers, recursive functions and cycles safely.
        changed = True
        while changed:
            changed = False
            for owner, target in edges:
                function, callee = self.functions[owner], self.functions[target]
                if not function.witness and callee.witness:
                    function.witness = [callee.name] + callee.witness
                    changed = True
        for call in self.calls:
            for target in sorted(call.resolved):
                function = self.functions[target]
                if function.witness:
                    detail = " → ".join([function.name] + function.witness)
                    self.findings.append(call.unit.finding(call.node, "CHAMADA COM REDIRECT", detail))
                    break
        return self.findings, self.warnings


def local_script(page, src, root):
    try:
        parts = urlsplit(src.strip())
    except ValueError:
        return None
    if parts.scheme or parts.netloc or not parts.path:
        return None
    path = (root / unquote(parts.path.lstrip("/")) if parts.path.startswith("/")
            else page.parent / unquote(parts.path)).resolve()
    return path if path.is_relative_to(root) else None


def scan_site(folder, files):
    folder = folder.resolve()
    paths = sorted((p.resolve() for p in files if p.suffix.lower() in HTML_EXTENSIONS | JS_EXTENSIONS
                    and not p.is_symlink() and p.resolve().is_relative_to(folder)),
                   key=lambda p: p.relative_to(folder).as_posix())
    units, docs, js_units, findings, warnings = [], [], {}, [], []
    for path in paths:
        relative = path.relative_to(folder).as_posix()
        try:
            source = decode_source(path)
        except (OSError, UnicodeError) as exc:
            warnings.append(f"{relative}: não foi possível ler o arquivo ({exc}).")
            continue
        if path.suffix.lower() in HTML_EXTENSIONS:
            doc = Document(relative, source)
            try:
                doc.finish()
            except (ValueError, AssertionError) as exc:
                warnings.append(f"{relative}: HTML parcialmente interpretado ({exc}).")
            units.extend(doc.units)
            findings.extend(doc.findings)
            docs.append((path, doc))
        else:
            unit = Unit(relative, relative, source)
            js_units[path.resolve()] = unit
            units.append(unit)
    peers = {unit.key: [] for unit in units}
    for path, doc in docs:
        group = list(doc.units)
        for src in doc.scripts:
            script = local_script(path, src, folder)
            if script in js_units and js_units[script] not in group:
                group.append(js_units[script])
        for unit in group:
            # A shared script may participate in multiple documents.
            peers[unit.key].extend(other for other in group if other is not unit
                                   and other not in peers[unit.key])
    analyzer = Analyzer(units, peers)
    javascript, js_warnings = analyzer.run()
    findings.extend(javascript)
    warnings.extend(js_warnings)
    findings = sorted(set(findings), key=lambda item: (item.file, item.line, item.column, item.kind))
    return findings, sorted(set(warnings)), len(paths)


def write_report(folder: Path, files) -> Path:
    findings, warnings, checked = scan_site(folder, list(files))
    lines = ["SITECLONER — LINKS E REDIRECIONAMENTOS", "",
             f"Arquivos HTML/JavaScript examinados: {checked}", f"Ocorrências: {len(findings)}", "",
             "Arquivo e linha referem-se à cópia final salva. As linhas começam em 1.",
             "Links: URLs com protocolo, //domínio e caminhos /a-partir-da-raiz.",
             "Caminhos relativos, #fragmentos e ?consultas não são listados.",
             "Redirecionamentos: location/href, location.assign/replace, meta refresh e chamadas",
             "de funções identificadas que levam a esses redirecionamentos (inclusive wrappers).", "",
             "Análise estática: indica código que PODE redirecionar; não executa JavaScript.",
             "Não garante detectar eval, aliases dinâmicos, imports de módulos, bibliotecas externas,",
             "callbacks indiretos, métodos de classes ou redirecionamentos do servidor.",
             "Funções de scripts locais ligados ao mesmo HTML são relacionadas quando identificáveis.",
             "Código minificado pode ter várias ocorrências na mesma linha; consulte os trechos listados.", ""]
    if not findings:
        lines.append("Nenhuma ocorrência identificada dentro do alcance da análise.")
    for finding in findings:
        lines.extend([f"Arquivo: {finding.file} | Linha: {finding.line} | {finding.kind}",
                      f"  Código/URL: {finding.code}"])
        if finding.detail:
            lines.append(f"  Detalhe: {finding.detail}")
        lines.append("")
    if warnings:
        lines.extend(["AVISOS — ANÁLISE PARCIAL", ""] + warnings + [""])
    # Never overwrite an original website asset, even if it has our report name.
    path = folder / REPORT_NAME
    sequence = 2
    while path.exists():
        path = folder / f"{Path(REPORT_NAME).stem}-{sequence}.txt"
        sequence += 1
    with path.open("x", encoding="utf-8", newline="\n") as output:
        output.write("\n".join(lines) + "\n")
    return path