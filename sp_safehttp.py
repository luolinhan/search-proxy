"""Outbound HTTP for /fetch and /crawl: public addresses only, bounded size, charset detection."""
import ipaddress
import re
import socket
import urllib.parse
import urllib.request
import zlib

import sp_config as C


class BlockedURLError(ValueError):
    pass


def _check_host(host, port):
    if not host:
        raise BlockedURLError("missing host")
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError("DNS lookup failed for {}: {}".format(host, exc))
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        mapped = getattr(address, "ipv4_mapped", None)
        if mapped is not None:
            address = mapped
        if not address.is_global or address.is_multicast:
            raise BlockedURLError("blocked: {} resolves to a non-public address".format(host))


def check_url(url):
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme not in ("http", "https"):
        raise BlockedURLError("blocked: only http(s) URLs are allowed")
    if parts.username or parts.password:
        raise BlockedURLError("blocked: credentials in URL are not allowed")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise BlockedURLError("blocked: invalid port")
    _check_host(parts.hostname, port)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    # urllib wires only 301/302/303/307; 308 (Permanent Redirect) raised HTTPError.
    # Reuse the 302 machinery and map 308 onto 307 semantics (method preserved).
    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return urllib.request.HTTPRedirectHandler.redirect_request(
            self, req, fp, 307 if code == 308 else code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeRedirectHandler)
_META_CHARSET_RE = re.compile(br"""<meta[^>]+charset\s*=\s*["']?\s*([a-zA-Z0-9_-]+)""", re.I)
_CTYPE_CHARSET_RE = re.compile(r"charset\s*=\s*[\"']?([a-zA-Z0-9_-]+)", re.I)
_CHARSET_ALIASES = {"gb2312": "gb18030", "gbk": "gb18030", "x-gbk": "gb18030", "utf8": "utf-8"}


def _decompress(raw, encoding, limit):
    if encoding in ("gzip", "x-gzip"):
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, limit)
    if encoding == "deflate":
        try:
            return zlib.decompressobj().decompress(raw, limit)
        except zlib.error:
            return zlib.decompressobj(-zlib.MAX_WBITS).decompress(raw, limit)
    return raw


def _decode(raw, content_type, truncated):
    candidates = []
    match = _CTYPE_CHARSET_RE.search(content_type or "")
    if match:
        candidates.append(match.group(1))
    meta = _META_CHARSET_RE.search(raw[:4096])
    if meta:
        candidates.append(meta.group(1).decode("ascii", "ignore"))
    candidates.append("utf-8")
    probe = raw[:-8] if truncated and len(raw) > 8 else raw
    for name in candidates:
        name = _CHARSET_ALIASES.get(name.lower(), name.lower())
        try:
            probe.decode(name)
            return raw.decode(name, errors="replace"), name
        except (LookupError, UnicodeDecodeError):
            continue
    try:
        probe.decode("gb18030")
        return raw.decode("gb18030", errors="replace"), "gb18030"
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), "utf-8"


def download(url, max_bytes=None):
    """Return dict(final_url, content_type, text, charset, truncated). Raises BlockedURLError."""
    check_url(url)
    limit = max_bytes or C.FETCH_MAX_BYTES
    request = urllib.request.Request(url, headers={
        "User-Agent": C.BROWSER_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,text/plain;q=0.8,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    })
    with _OPENER.open(request, timeout=C.FETCH_TIMEOUT) as response:
        final_url = response.geturl()
        content_type = response.headers.get("Content-Type", "")
        encoding = (response.headers.get("Content-Encoding") or "").strip().lower()
        raw = response.read(limit + 1)
    truncated = len(raw) > limit
    raw = _decompress(raw[:limit], encoding, limit)
    text, charset = _decode(raw, content_type, truncated)
    return {"final_url": final_url, "content_type": content_type, "text": text,
            "charset": charset, "truncated": truncated}


def content_kind(content_type, text):
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype in ("text/html", "application/xhtml+xml"):
        return "html"
    if ctype.startswith("text/") or ctype in ("application/json", "application/xml", "application/rss+xml",
                                               "application/atom+xml", "application/javascript"):
        return "text"
    if not ctype and re.search(r"<html|<body|<!doctype html", text[:2000], re.I):
        return "html"
    return "unsupported"
