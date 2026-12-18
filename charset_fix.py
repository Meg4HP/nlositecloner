"""Place the traditional engine's charset annotation inside the HTML root."""
from html.parser import HTMLParser
import re

MARKER = "fix de charset/codificacao"
_ENGINE_BLOCK = re.compile(
    r'<!-- Added by HTTrack -->(?P<meta><meta http-equiv="content-type" '
    r'content="text/html;charset=[^"<>]*" />)<!-- /Added by HTTrack -->'
)


class _CharsetAnnotations(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.text = text
        self.lines = [0] + [match.end() for match in re.finditer('\n', text)]
        self.html_end = None
        self.blocks = []

    def source_position(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag == 'html' and self.html_end is None:
            self.html_end = self.source_position() + len(self.get_starttag_text())

    def handle_comment(self, data):
        if data != ' Added by HTTrack ':
            return
        match = _ENGINE_BLOCK.match(self.text, self.source_position())
        if match:
            self.blocks.append(match)


def fix_charset_annotation(data: bytes) -> bytes:
    # Latin-1 is a reversible byte mapping here, not a charset conversion.
    # Keep the original meta and document bytes, including non-UTF-8 pages.
    if b'<!-- Added by HTTrack -->' not in data:
        return data
    text = data.decode('latin-1')
    parser = _CharsetAnnotations(text)
    parser.feed(text)
    if not parser.blocks:
        return data
    edits = []
    for block in parser.blocks:
        # With no explicit <html>, retain the existing meta alone rather than
        # adding an annotation outside a root or inventing an HTML wrapper.
        replacement = block.group('meta') if parser.html_end is None else ''
        edits.append((block.start(), block.end(), replacement))
    if parser.html_end is not None:
        annotation = ''.join('<!-- ' + MARKER + ' -->' + block.group('meta')
                             + '<!-- /' + MARKER + ' -->' for block in parser.blocks)
        edits.append((parser.html_end, parser.html_end, annotation))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text.encode('latin-1')


def fix_output_charsets(paths):
    for path in paths:
        if path.suffix.lower() not in {'.html', '.htm', '.xhtml'}:
            continue
        before = path.read_bytes()
        after = fix_charset_annotation(before)
        if after != before:
            path.write_bytes(after)
