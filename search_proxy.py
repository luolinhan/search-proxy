#!/usr/bin/env python3
"""search-proxy v3: aggregated SearXNG search with reranking, engine health tracking and safe fetch.

Endpoints: GET/POST /search, GET /fetch?url=, GET /crawl?url=, GET /health (/metrics), POST batch.
Python 3.6 compatible, stdlib only. Modules sp_*.py must sit next to this file.
"""
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

import sp_config as C
import sp_engines as E
import sp_html as H
import sp_safehttp as S
import sp_search as SR

START_TIME = time.time()
_FETCH_SEM = threading.BoundedSemaphore(C.MAX_CONCURRENT_FETCHES)
PRIMARY_ENGINES = list(OrderedDict.fromkeys(C.GROUP_EN + C.GROUP_ZH))


def health_payload():
    return {
        "status": "ok", "service": "search-proxy", "version": C.VERSION, "engine": "searxng",
        "searxng_url": C.SEARXNG_URL, "uptime_seconds": round(time.time() - START_TIME, 1),
        "search_health": E.search_health(PRIMARY_ENGINES),
        "cache": SR.CACHE.snapshot(), "stale_cache": SR.STALE_CACHE.snapshot(),
        "stats": SR.stats_snapshot(), "engine_state": E.snapshot(),
        "config": {
            "groups": {"en": list(C.GROUP_EN), "zh": list(C.GROUP_ZH), "news_en": list(C.GROUP_NEWS_EN),
                       "news_zh": list(C.GROUP_NEWS_ZH), "backup": list(C.GROUP_BACKUP)},
            "valid_engines": list(C.VALID_ENGINES), "engine_min_interval": C.ENGINE_MIN_INTERVAL,
            "block_cooldown": [C.BLOCK_COOLDOWN_BASE, C.BLOCK_COOLDOWN_MAX],
            "error_cooldown": [C.ERROR_COOLDOWN_BASE, C.ERROR_COOLDOWN_MAX],
            "fallback_min_results": C.FALLBACK_MIN_RESULTS, "language": C.SEARCH_LANGUAGE,
            "fetch_max_bytes": C.FETCH_MAX_BYTES,
            # Kept for older MCP wrappers that print these keys.
            "default_engine_priority": list(C.GROUP_EN), "doc_engine_priority": list(C.GROUP_EN),
            "fresh_engine_priority": list(C.GROUP_EN + C.GROUP_NEWS_EN), "policy_engine_priority": list(C.GROUP_ZH),
        },
    }


def _fail(op, url, detail):
    sys.stderr.write("[search-proxy] {} fail url={} detail={}\n".format(
        op, str(url)[:200], str(detail)[:200]))
    sys.stderr.flush()


def fetch_payload(url, max_length):
    """Return (http_code, payload) for a fetch request."""
    started = time.time()
    SR.inc("fetch_requests")
    try:
        with _FETCH_SEM:
            page = S.download(url)
        kind = S.content_kind(page["content_type"], page["text"])
        if kind == "unsupported":
            return 415, {"url": url, "error": "unsupported content type: " + (page["content_type"] or "unknown")}
        title, used_main, content = "", False, page["text"]
        if kind == "html":
            extracted = H.extract(page["text"], page["final_url"])
            title, used_main, content = extracted["title"], extracted["used_main"], extracted["content"]
        if max_length > 0 and len(content) > max_length:
            content = content[:max_length] + "\n\n... [truncated]"
        return 200, {"url": url, "final_url": page["final_url"], "title": title, "content": content,
                     "length": len(content), "content_type": page["content_type"], "charset": page["charset"],
                     "main_content": used_main, "download_truncated": page["truncated"],
                     "elapsed_ms": int((time.time() - started) * 1000)}
    except S.BlockedURLError as exc:
        return 400, {"url": url, "error": str(exc)}
    except urllib.error.HTTPError as exc:
        _fail("fetch", url, "HTTP {} {}".format(exc.code, exc.reason))
        return 502, {"url": url, "error": "HTTP Error {}: {}".format(exc.code, exc.reason),
                     "elapsed_ms": int((time.time() - started) * 1000)}
    except Exception as exc:  # noqa: BLE001
        _fail("fetch", url, exc)
        return 502, {"url": url, "error": str(exc)[:300], "elapsed_ms": int((time.time() - started) * 1000)}


def crawl_payload(url):
    started = time.time()
    SR.inc("crawl_requests")
    try:
        with _FETCH_SEM:
            page = S.download(url)
        links = H.extract_links(page["text"], page["final_url"], C.CRAWL_MAX_LINKS)
        return 200, {"url": url, "final_url": page["final_url"], "depth": 1, "links": links,
                     "total_links": len(links), "elapsed_ms": int((time.time() - started) * 1000)}
    except S.BlockedURLError as exc:
        return 400, {"url": url, "error": str(exc)}
    except urllib.error.HTTPError as exc:
        _fail("crawl", url, "HTTP {} {}".format(exc.code, exc.reason))
        return 502, {"url": url, "error": "HTTP Error {}: {}".format(exc.code, exc.reason)}
    except Exception as exc:  # noqa: BLE001
        _fail("crawl", url, exc)
        return 502, {"url": url, "error": str(exc)[:300], "elapsed_ms": int((time.time() - started) * 1000)}


def _pick(params, *names, **kwargs):
    for name in names:
        if name in params:
            value = params[name]
            if isinstance(value, list):
                return value[0] if value else kwargs.get("default", "")
            return value
    return kwargs.get("default", "")


def _int(value, default, low, high):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _truthy(value):
    return value is True or str(value).strip().lower() in ("1", "true", "yes", "on")


def search_payload(params):
    query = str(_pick(params, "q", "query", default="")).strip()
    if not query:
        return 400, {"error": "missing query parameter"}
    try:
        result = SR.search(query, _pick(params, "engine", default="") or None,
                           _int(_pick(params, "num", "count", "num_results", default=10), 10, 1, 10),
                           skip_cache=_truthy(_pick(params, "nocache", "no_cache", "cache_bust", default="")),
                           time_range=str(_pick(params, "time_range", default="") or "") or None)
    except ValueError as exc:
        return 400, {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": str(exc)[:300]}
    return 200, result


def batch_payload(items):
    if not isinstance(items, list):
        return 400, {"error": "batch requires a JSON array"}
    if len(items) > C.BATCH_MAX_ITEMS:
        return 400, {"error": "max {} items per batch".format(C.BATCH_MAX_ITEMS)}
    results = []
    for item in items:
        if not isinstance(item, dict):
            results.append({"error": "each item must be a JSON object"})
            continue
        action = item.get("action", "")
        if action == "fetch":
            _, payload = fetch_payload(item.get("url", ""), _int(item.get("max_length"), 10000, 0, 50000))
        elif action == "crawl":
            _, payload = crawl_payload(item.get("url", ""))
        elif action == "search":
            _, payload = search_payload(item)
        else:
            payload = {"error": "unknown action: {}".format(action)}
        payload["action"] = action
        results.append(payload)
    return 200, {"batch_size": len(results), "results": results}


class SearchHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Access log without query strings, so search terms and fetched URLs stay out of the journal.
        try:
            message = (format % args) if args else str(format)
            message = message.replace(self.path, urllib.parse.urlsplit(self.path).path)
            sys.stderr.write("[search-proxy] " + message + "\n")
        except Exception:  # noqa: BLE001
            pass

    def _json(self, code, data, headers=None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(str(key), str(value))
        self.end_headers()
        self.wfile.write(body)

    def _search(self, params):
        code, result = search_payload(params)
        headers = {}
        if code == 200:
            headers = {
                "X-Search-Engine": result.get("engine", ""),
                "X-Search-Cache": "bypass" if result.get("cache_bypassed") else ("hit" if result.get("cache_hit") else "miss"),
                "X-Search-Fallback": "1" if result.get("fallback_used") else "0",
                "X-Search-Time-Range": result.get("time_range", ""),
                "X-Search-Profile": result.get("query_profile", ""),
                "X-Search-Quality": str(result.get("quality_score", "")),
            }
        self._json(code, result, headers)

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        if parsed.path in ("/health", "/metrics"):
            self._json(200, health_payload())
        elif parsed.path == "/search":
            self._search(params)
        elif parsed.path == "/fetch":
            self._json(*fetch_payload(_pick(params, "url", default=""),
                                      _int(_pick(params, "max_length", default=10000), 10000, 0, 200000)))
        elif parsed.path == "/crawl":
            self._json(*crawl_payload(_pick(params, "url", default="")))
        else:
            self._json(404, {"error": "use /search?q=QUERY, /fetch?url=URL, /crawl?url=URL, /health"})

    def do_POST(self):
        length = _int(self.headers.get("Content-Length", 0), 0, 0, 10 ** 9)
        if length > C.MAX_BODY_BYTES:
            self._json(413, {"error": "request body too large"})
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8") if length else "{}")
        except (ValueError, UnicodeDecodeError):
            self._json(400, {"error": "invalid JSON"})
            return
        if isinstance(data, list):
            self._json(*batch_payload(data))
        elif isinstance(data, dict) and data.get("action") == "batch":
            self._json(*batch_payload(data.get("items")))
        elif isinstance(data, dict):
            self._search(data)
        else:
            self._json(400, {"error": "expected JSON object or array"})


class SearchHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    server = SearchHTTPServer((C.HOST, C.PORT), SearchHandler)
    print("[search-proxy] v{} listening on {}:{} backend={}".format(C.VERSION, C.HOST, C.PORT, C.SEARXNG_URL))
    print("[search-proxy] groups en={} zh={} news_en={} news_zh={} backup={}".format(
        ",".join(C.GROUP_EN), ",".join(C.GROUP_ZH), ",".join(C.GROUP_NEWS_EN), ",".join(C.GROUP_NEWS_ZH),
        ",".join(C.GROUP_BACKUP)))
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
