"""Resolve local report links in their original context before publishing an edition."""
import os
from pathlib import Path
import re
from urllib.parse import quote, unquote, urlsplit, urlunsplit

_HTML = re.compile(r'''(?i)\b(?:src|href)\s*=\s*(?P<q>["'])(?P<url>.*?)(?P=q)''')
_MD = re.compile(r'''(?:\]\(\s*<?|^\s*\[[^\]\n]+\]:\s*<?)(?P<url>[^<>\s)]+)''', re.MULTILINE)


def local_links(source, content=None):
    source = Path(source)
    if content is None:
        content = source.read_text(encoding="utf-8")
    for match in (_HTML if source.suffix == ".html" else _MD).finditer(content):
        url = urlsplit(match["url"])
        if url.scheme or url.netloc or not url.path:
            continue
        path = Path(os.path.abspath(source.parent / unquote(url.path)))
        yield match, url, path


def portable_text(source, folder, redirects=None):
    content = Path(source).read_text(encoding="utf-8")
    chunks = []
    end = 0
    for match, url, path in local_links(source, content):
        target = (redirects or {}).get(path, path)
        relative = quote(os.path.relpath(target, folder), safe="/~:@!$&'*+,;=-_")
        chunks.extend((content[end:match.start("url")],
                       urlunsplit(("", "", relative, url.query, url.fragment))))
        end = match.end("url")
    return "".join(chunks) + content[end:]
