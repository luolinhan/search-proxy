#!/usr/bin/env python3
"""
Threaded search proxy service backed by SearXNG.
v2: Added content fetch (/fetch), web crawl (/crawl), batch (/batch),
    query expansion, semantic reranking, and domain authority scoring.
"""

import copy
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

HOST = os.environ.get("SEARCH_HOST", "0.0.0.0")
PORT = int(os.environ.get("SEARCH_PORT", "8899"))
SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://127.0.0.1:8080/search")
USER_AGENT = os.environ.get("SEARCH_USER_AGENT", "SearchProxy/2.1")
SEARCH_TIMEOUT = float(os.environ.get("SEARCH_TIMEOUT", "20"))
FETCH_TIMEOUT = float(os.environ.get("FETCH_TIMEOUT", "10"))
CACHE_TTL_SECONDS = int(os.environ.get("SEARCH_CACHE_TTL_SECONDS", "120"))
NEGATIVE_CACHE_TTL_SECONDS = int(os.environ.get("SEARCH_CACHE_NEGATIVE_TTL_SECONDS", "20"))
CACHE_MAX_ITEMS = int(os.environ.get("SEARCH_CACHE_MAX_ITEMS", "200"))
FALLBACK_MIN_RESULTS = max(1, int(os.environ.get("SEARCH_FALLBACK_MIN_RESULTS", "3")))
CRAWL_MAX_DEPTH = int(os.environ.get("CRAWL_MAX_DEPTH", "2"))
CRAWL_MAX_LINKS = int(os.environ.get("CRAWL_MAX_LINKS", "50"))
BATCH_MAX_ITEMS = int(os.environ.get("BATCH_MAX_ITEMS", "10"))

# ============================================================
# Query expansion dictionary - lightweight built-in synonyms
# ============================================================
QUERY_EXPANSIONS = {
    "mcp": ["model context protocol", "mcp server"],
    "claude": ["anthropic claude", "claude ai"],
    "api": ["api reference", "api documentation"],
    "cli": ["command line", "cli tool"],
    "sdk": ["software development kit", "sdk"],
    "agent": ["ai agent", "autonomous agent"],
    "llm": ["large language model", "llm"],
    "rag": ["retrieval augmented generation", "rag"],
    "benchmark": ["performance benchmark", "evaluation"],
    "openclaw": ["openclaw agent"],
    "qwen": ["alibaba qwen", "tongyi qianwen"],
    "gemini": ["google gemini", "deepmind gemini"],
    "docker": ["docker container", "docker compose"],
    "kubernetes": ["k8s", "kubernetes"],
    "linux": ["linux"],
}

# ============================================================
# Domain authority scores for semantic reranking
# ============================================================
DOMAIN_AUTHORITY = {
    "github.com": 5.0,
    "docs.github.com": 4.5,
    "anthropic.com": 5.0,
    "openai.com": 5.0,
    "google.com": 4.5,
    "microsoft.com": 4.5,
    "aws.amazon.com": 4.5,
    "docs.aws.amazon.com": 4.5,
    "developer.mozilla.org": 5.0,
    "stackoverflow.com": 4.0,
    "medium.com": 3.0,
    "substack.com": 3.0,
    "reddit.com": 3.5,
    "wikipedia.org": 4.5,
    "arxiv.org": 5.0,
    "huggingface.co": 4.5,
    "qwen.ai": 5.0,
    "alibabacloud.com": 4.0,
    "aliyun.com": 4.0,
    "cn.aliyun.com": 4.0,
    "dashscope.aliyuncs.com": 4.0,
    "code.claude.com": 5.0,
    "support.claude.com": 4.5,
    "npmjs.com": 3.5,
    "pypi.org": 4.0,
    "rust-lang.org": 4.5,
    "golang.org": 4.5,
    "python.org": 4.5,
    "nodejs.org": 4.5,
    "ibm.com": 4.0,
    "news.cn": 4.5,
    "xinhuanet.com": 4.5,
    "tsinghua.edu.cn": 4.5,
    "stanford.edu": 5.0,
    "hai.stanford.edu": 5.0,
}


def _engine_priority_from_env(name, fallback):
    raw_value = os.environ.get(name, ",".join(fallback))
    engines = []
    for item in raw_value.split(","):
        normalized = str(item or "").strip().lower()
        if normalized in {"", "auto", "default", "balanced"}:
            continue
        if normalized in {"ddg", "duckduckgo"}:
            normalized = "duckduckgo"
        if normalized not in {"duckduckgo", "google"}:
            continue
        if normalized not in engines:
            engines.append(normalized)
    return tuple(engines or list(fallback))


DEFAULT_ENGINE_PRIORITY = _engine_priority_from_env(
    "SEARCH_ENGINE_PRIORITY",
    ("google", "duckduckgo"),
)
FRESH_ENGINE_PRIORITY = _engine_priority_from_env(
    "SEARCH_FRESH_ENGINE_PRIORITY",
    ("google", "duckduckgo"),
)
DOC_ENGINE_PRIORITY = _engine_priority_from_env(
    "SEARCH_DOC_ENGINE_PRIORITY",
    ("google", "duckduckgo"),
)

START_TIME = time.time()

FRESH_HINTS = (
    "最新", "最近", "今天", "今日", "现在", "实时",
    "breaking", "live", "latest", "today", "current", "now", "recent",
    "news", "price", "stock", "market", "release", "update",
    "版本", "发布", "增长", "earnings", "vix", "10y",
)
DOC_HINTS = (
    "docs", "documentation", "api", "reference", "manual",
    "github", "release notes", "spec", "specification", "mcp",
    "cli", "文档", "接口", "参考", "手册", "说明", "教程",
)

QUALITY_SCORE_THRESHOLD = float(os.environ.get("SEARCH_QUALITY_SCORE_THRESHOLD", "4.0"))
TIME_RANGE_DAY_HINTS = (
    "today", "now", "breaking", "live", "hour", "hours", "minute", "minutes",
    "今天", "今日", "现在", "实时",
)
TIME_RANGE_WEEK_HINTS = (
    "latest", "recent", "new", "release", "releases", "update",
    "news", "price", "stock", "market", "earnings", "feature", "features",
    "launch", "patch", "最新", "最近", "更新", "版本", "发布",
)
QUERY_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "how", "in", "is", "it", "of", "on", "or", "the", "to", "what",
    "when", "where", "which", "who", "why", "with",
}
TRACKING_PARAMS = {
    "fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "ref", "source",
    "utm_campaign", "utm_content", "utm_medium", "utm_source", "utm_term",
}

# Date patterns for freshness detection
DATE_PATTERN = re.compile(
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"\s+\d{1,2},?\s+\d{4}|"
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|"
    r"\d{1,2}\s+(?:days?|weeks?|months?|hours?|minutes?)\s+ago",
    re.IGNORECASE,
)

# ============================================================
# HTML stripping for content fetch
# ============================================================
class _HTMLStripper(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self)
        self._reset_state()

    def _reset_state(self):
        self._text = []
        self._skip = False
        self._in_a = False
        self._link_href = ""
        self._link_text = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "nav", "footer", "header"):
            self._skip = True
        elif tag in ("br", "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr"):
            self._text.append("\n")
        elif tag == "a":
            self._in_a = True
            self._link_text = ""
            for name, value in attrs:
                if name == "href":
                    self._link_href = value
                    break
        elif tag == "img":
            for name, value in attrs:
                if name == "alt" and value:
                    self._text.append("![{}]".format(value))
                    break
        elif tag in ("ul", "ol"):
            self._text.append("\n")
        elif tag == "blockquote":
            self._text.append("\n> ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "nav", "footer", "header"):
            self._skip = False
        elif tag == "a" and self._in_a:
            self._in_a = False
            if self._link_href and not self._link_href.startswith("#"):
                link_text = self._link_text.strip()[:80]
                if link_text:
                    self._text.append("[{}]({})".format(link_text, self._link_href))
                else:
                    try:
                        parsed = urllib.parse.urlparse(self._link_href)
                        display = parsed.netloc or parsed.path.split("/")[-1] or "link"
                        self._text.append("[{}]({})".format(display, self._link_href))
                    except Exception:
                        self._text.append("[link]({})".format(self._link_href))
            self._link_href = ""
            self._link_text = ""

    def handle_data(self, data):
        if not self._skip:
            if self._in_a:
                self._link_text += data
            else:
                self._text.append(data)

    def get_text(self):
        text = "".join(self._text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def _strip_html(html):
    """Convert HTML to clean text/markdown."""
    stripper = _HTMLStripper()
    try:
        stripper.feed(html)
        return stripper.get_text()
    except Exception:
        # Fallback: simple regex strip
        text = re.sub(r"<[^>]+>", " ", html)
        return re.sub(r"\s+", " ", text).strip()


# ============================================================
# Content fetch
# ============================================================
def _fetch_url(url, timeout=None):
    """Fetch URL and return clean text content."""
    if timeout is None:
        timeout = FETCH_TIMEOUT
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", errors="replace")
    return _strip_html(html)


def _download_html(url, timeout=None):
    """Fetch URL and return raw HTML."""
    if timeout is None:
        timeout = FETCH_TIMEOUT
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _extract_links(html, base_url):
    """Extract all <a> links from HTML."""
    class _LinkExtractor(HTMLParser):
        def __init__(self):
            HTMLParser.__init__(self)
            self.links = []
            self._current_text = ""

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                href = None
                for name, value in attrs:
                    if name == "href":
                        href = value
                        break
                if href and not href.startswith(("#", "javascript:", "mailto:")):
                    # Resolve relative URLs
                    try:
                        full_url = urllib.parse.urljoin(base_url, href)
                        self.links.append({"url": full_url, "text": self._current_text.strip()[:100]})
                    except Exception:
                        pass
                self._current_text = ""

        def handle_data(self, data):
            self._current_text += data

    extractor = _LinkExtractor()
    extractor.feed(html)
    return extractor.links


# ============================================================
# Query expansion
# ============================================================
def _expand_query(query):
    """Expand a short query with synonyms/related terms."""
    tokens = _query_tokens(query)
    if len(tokens) > 3:
        return query  # Only expand short queries

    expansions = []
    for token in tokens:
        for key, synonyms in QUERY_EXPANSIONS.items():
            if token == key or key in token:
                expansions.extend(synonyms)
                break

    if not expansions:
        return query

    # Build expanded query, avoid duplicating original tokens
    expanded_parts = [query]
    for exp in expansions[:3]:  # Limit to 3 expansions
        if exp not in query.lower():
            expanded_parts.append(exp)

    return " ".join(expanded_parts)


# ============================================================
# Query profiling helpers
# ============================================================
def _query_profile(query):
    if _is_fresh_query(query):
        return "fresh"
    if _is_doc_query(query):
        return "docs"
    return "general"


def _query_time_range(query):
    lower = query.casefold()
    if any(token in lower for token in TIME_RANGE_DAY_HINTS):
        return "day"
    if any(token in lower for token in TIME_RANGE_WEEK_HINTS):
        return "week"
    return None


def _query_tokens(query):
    tokens = []
    for token in re.findall(r"[^\W_]+", query.casefold()):
        if token in QUERY_STOPWORDS:
            continue
        if len(token) <= 1 and not re.search(r"[一-鿿]", token):
            continue
        tokens.append(token)
    return tokens


def _normalize_url(url):
    raw = (url or "").strip()
    parsed = urllib.parse.urlsplit(raw)
    if not parsed.scheme and not parsed.netloc:
        return raw
    filtered = []
    for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() in TRACKING_PARAMS:
            continue
        filtered.append((key, value))
    normalized_query = urllib.parse.urlencode(filtered)
    path = parsed.path.rstrip("/") or "/"
    if path == "/" and parsed.path == "":
        path = ""
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc.lower(), path, normalized_query, ""))


def _result_host(url):
    return urllib.parse.urlsplit(_normalize_url(url)).netloc.casefold()


# ============================================================
# Enhanced semantic reranking with domain authority
# ============================================================
def _score_result(query_tokens, query_lower, result, seen_hosts=None):
    """Score a single search result with semantic heuristics."""
    title = (result.get("title") or "").casefold()
    snippet = (result.get("snippet") or "").casefold()
    normalized_url = _normalize_url(result.get("url") or "")
    parsed = urllib.parse.urlsplit(normalized_url)
    host = parsed.netloc.casefold()
    path = parsed.path.casefold()
    score = 0.0

    # --- Keyword matching (existing) ---
    for token in query_tokens:
        if token in title:
            score += 2.5
        elif token in snippet:
            score += 1.0
        if token in host:
            score += 1.5
        if token in path:
            score += 0.5

    # --- Lead token bonus ---
    if query_tokens:
        lead = query_tokens[0]
        if lead and lead in title[:80]:
            score += 1.0
        if lead and lead in host:
            score += 1.0

    # --- Domain authority ---
    if "github.com" in host and (
        "github" in query_lower or
        any(token in query_lower for token in ("release", "releases", "mcp", "cli", "api", "docs", "documentation", "reference", "issues", "pull", "request"))
    ):
        score += 3.0

    domain_score = 0.0
    for domain, authority in DOMAIN_AUTHORITY.items():
        if host == domain or host.endswith("." + domain):
            domain_score = authority
            break
    score += domain_score

    # --- Path quality ---
    if any(marker in path for marker in ("docs", "doc", "api", "reference", "release", "releases", "changelog", "changes", "blog", "guide", "guides", "learn", "manual", "help")):
        score += 1.5

    # --- Title position bonus ---
    if query_tokens and title.startswith(query_tokens[0]):
        score += 1.5

    # --- Snippet richness ---
    snippet_len = len(result.get("snippet") or "")
    if snippet_len > 100:
        score += 0.5
    if snippet_len > 200:
        score += 0.5

    # --- Freshness bonus ---
    if DATE_PATTERN.search(result.get("snippet") or ""):
        score += 1.0

    # --- Host diversity penalty ---
    if seen_hosts is not None and host in seen_hosts:
        score -= 2.0  # Penalize duplicate hosts

    # --- Original bonus (unchanged) ---
    if query_tokens and any(token in host for token in query_tokens[:2]):
        score += 1.0

    return score


def _rank_results(query, results, limit):
    """Rank and deduplicate results with semantic scoring."""
    query_tokens = _query_tokens(query)
    query_lower = query.casefold()
    seen_urls = set()
    seen_hosts = {}  # host -> count for diversity penalty
    scored = []

    for index, item in enumerate(results):
        normalized_url = _normalize_url(item.get("url") or "")
        dedupe_key = normalized_url.casefold()
        if dedupe_key and dedupe_key in seen_urls:
            continue
        if dedupe_key:
            seen_urls.add(dedupe_key)

        host = _result_host(item.get("url") or "")
        host_count = seen_hosts.get(host, 0)
        score = _score_result(query_tokens, query_lower, item, seen_hosts=seen_hosts if host_count > 0 else None)
        seen_hosts[host] = host_count + 1

        scored.append((score, index, {**item, "url": normalized_url}))

    scored.sort(key=lambda item: (-item[0], item[1]))
    trimmed = [item for _, _, item in scored[:limit]]
    top_score = scored[0][0] if scored else 0.0
    quality_score = sum(s for s, _, _ in scored[:max(1, min(3, len(scored)))]) if scored else 0.0
    return trimmed, top_score, quality_score


def _quality_threshold(query):
    if _is_doc_query(query):
        return QUALITY_SCORE_THRESHOLD + 1.5
    if _is_fresh_query(query):
        return QUALITY_SCORE_THRESHOLD + 1.0
    return QUALITY_SCORE_THRESHOLD


_STAT_LOCK = threading.Lock()
_STATS = {
    "search_requests": 0,
    "backend_attempts": 0,
    "backend_errors": 0,
    "fallback_requests": 0,
    "fetch_requests": 0,
    "crawl_requests": 0,
    "query_expansions": 0,
}


def _inc_stat(name, value=1):
    with _STAT_LOCK:
        _STATS[name] = _STATS.get(name, 0) + value


def _stats_snapshot():
    with _STAT_LOCK:
        return dict(_STATS)


class TTLCache:
    def __init__(self, ttl_seconds, negative_ttl_seconds, max_items):
        self.ttl_seconds = ttl_seconds
        self.negative_ttl_seconds = negative_ttl_seconds
        self.max_items = max_items
        self._lock = threading.Lock()
        self._data = OrderedDict()
        self.hits = 0
        self.misses = 0

    def _purge_locked(self):
        now = time.time()
        expired = [key for key, (expires_at, _) in self._data.items() if expires_at <= now]
        for key in expired:
            self._data.pop(key, None)
        while len(self._data) > self.max_items:
            self._data.popitem(last=False)

    def get(self, key):
        with self._lock:
            entry = self._data.get(key)
            if not entry:
                self.misses += 1
                return None
            expires_at, value = entry
            if expires_at <= time.time():
                self._data.pop(key, None)
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return copy.deepcopy(value)

    def set(self, key, value, negative=False):
        ttl = self.negative_ttl_seconds if negative else self.ttl_seconds
        with self._lock:
            self._data[key] = (time.time() + ttl, copy.deepcopy(value))
            self._data.move_to_end(key)
            self._purge_locked()

    def snapshot(self):
        with self._lock:
            self._purge_locked()
            return {
                "ttl_seconds": self.ttl_seconds,
                "negative_ttl_seconds": self.negative_ttl_seconds,
                "max_items": self.max_items,
                "size": len(self._data),
                "hits": self.hits,
                "misses": self.misses,
            }


CACHE = TTLCache(CACHE_TTL_SECONDS, NEGATIVE_CACHE_TTL_SECONDS, CACHE_MAX_ITEMS)


def _normalize_query(query):
    return re.sub(r"\s+", " ", query).strip()


def _normalize_engine(engine):
    value = str(engine or "").strip().lower()
    if value in {"", "auto", "default", "balanced"}:
        return ""
    if value in {"ddg", "duckduckgo"}:
        return "duckduckgo"
    if value == "google":
        return value
    raise ValueError("unsupported engine: " + engine)


def _is_fresh_query(query):
    lower = query.lower()
    return any(token in lower for token in FRESH_HINTS)


def _is_doc_query(query):
    lower = query.lower()
    return any(token in lower for token in DOC_HINTS)


def _choose_engine_priority(query, requested_engine):
    if requested_engine:
        return (requested_engine,)
    if _is_fresh_query(query):
        return FRESH_ENGINE_PRIORITY
    if _is_doc_query(query):
        return DOC_ENGINE_PRIORITY
    return DEFAULT_ENGINE_PRIORITY


def _search_once(query, engine, num, time_range=None):
    fetch_limit = min(20, max(num * 2, 10))
    params = {"q": query, "format": "json"}
    if engine:
        params["engines"] = engine
    if time_range:
        params["time_range"] = time_range

    url = SEARXNG_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    started = time.time()

    try:
        with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError("SearXNG HTTP error: {}".format(exc.code)) from exc
    except Exception as exc:
        raise RuntimeError("SearXNG error: {}".format(exc)) from exc

    if data.get("error"):
        raise RuntimeError(str(data["error"]))

    results = []
    for item in data.get("results", [])[:fetch_limit]:
        results.append({
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("content", ""),
            "engine": item.get("engine", ""),
        })

    return {
        "engine": engine or str(data.get("engine") or ""),
        "results": results,
        "elapsed_ms": int((time.time() - started) * 1000),
    }


def _search(query, engine, num, skip_cache=False):
    normalized_query = _normalize_query(query)
    requested_engine = _normalize_engine(engine)
    query_profile = _query_profile(normalized_query)
    time_range = _query_time_range(normalized_query)
    cache_key = "{}\0{}\0{}\0{}\0{}".format(
        normalized_query.casefold(), requested_engine, num, query_profile, time_range or ""
    )
    started = time.time()

    _inc_stat("search_requests")
    if not skip_cache:
        cached = CACHE.get(cache_key)
        if cached is not None:
            cached["cache_hit"] = True
            cached["cache_bypassed"] = False
            cached["latency_ms"] = 0
            return cached

    attempts = []
    warnings = []
    best_payload = None
    best_quality = -1.0
    best_count = -1
    fallback_used = False
    quality_threshold = _quality_threshold(normalized_query)
    fetch_limit = min(20, max(num * 2, 10))

    for candidate in _choose_engine_priority(normalized_query, requested_engine):
        attempts.append(candidate)
        _inc_stat("backend_attempts")
        try:
            payload = _search_once(normalized_query, candidate, fetch_limit, time_range=time_range)
        except Exception as exc:
            if time_range:
                try:
                    payload = _search_once(normalized_query, candidate, fetch_limit, time_range=None)
                    warnings.append("{}: relaxed time_range after {}".format(candidate, exc))
                except Exception as fallback_exc:
                    _inc_stat("backend_errors")
                    warnings.append("{}: {}".format(candidate, fallback_exc))
                    continue
            else:
                _inc_stat("backend_errors")
                warnings.append("{}: {}".format(candidate, exc))
                continue

        ranked_results, top_score, payload_quality = _rank_results(normalized_query, payload["results"], num)
        payload["results"] = ranked_results
        payload["top_score"] = round(top_score, 3)
        payload["quality_score"] = round(payload_quality, 3)
        payload["time_range"] = time_range or ""
        payload["query_profile"] = query_profile

        result_count = len(ranked_results)
        if payload_quality > best_quality or (payload_quality == best_quality and result_count > best_count):
            best_payload = payload
            best_quality = payload_quality
            best_count = result_count
        if requested_engine or (result_count >= min(num, FALLBACK_MIN_RESULTS) and payload_quality >= quality_threshold):
            break

    # --- Query expansion: only if results are insufficient ---
    if len(attempts) == 1 and best_count < num and len(_query_tokens(normalized_query)) <= 3:
        expanded = _expand_query(normalized_query)
        if expanded != normalized_query:
            _inc_stat("query_expansions")
            try:
                expanded_payload = _search_once(expanded, attempts[0], fetch_limit, time_range=time_range)
                expanded_ranked, _, expanded_quality = _rank_results(normalized_query, expanded_payload["results"], num)
                if len(expanded_ranked) > best_count or expanded_quality > best_quality:
                    best_payload = {
                        "engine": expanded_payload["engine"],
                        "results": expanded_ranked,
                        "elapsed_ms": expanded_payload["elapsed_ms"],
                        "top_score": round(expanded_ranked[0][0] if expanded_ranked else 0.0, 3),
                        "quality_score": round(expanded_quality, 3),
                        "time_range": time_range or "",
                        "query_profile": query_profile,
                    }
                    best_count = len(expanded_ranked)
                    best_quality = expanded_quality
                    warnings.append("query expanded: '{}' -> '{}'".format(normalized_query, expanded))
                    fallback_used = True
                    _inc_stat("fallback_requests")
            except Exception as exc:
                warnings.append("query expansion failed: {}".format(exc))

    if len(attempts) > 1:
        _inc_stat("fallback_requests")
        fallback_used = True

    if best_payload is None:
        best_payload = {
            "engine": requested_engine or "",
            "results": [],
            "elapsed_ms": 0,
            "top_score": 0.0,
            "quality_score": 0.0,
            "time_range": time_range or "",
            "query_profile": query_profile,
        }

    result = {
        "query": query,
        "query_normalized": normalized_query,
        "query_profile": query_profile,
        "time_range": time_range or "",
        "engine": best_payload.get("engine") or requested_engine or "",
        "attempted_engines": attempts,
        "fallback_used": fallback_used,
        "cache_hit": False,
        "cache_bypassed": bool(skip_cache),
        "latency_ms": max(0, int((time.time() - started) * 1000)),
        "top_score": round(float(best_payload.get("top_score") or 0.0), 3),
        "quality_score": round(float(best_payload.get("quality_score") or best_quality or 0.0), 3),
        "results": best_payload.get("results", []),
        "total": len(best_payload.get("results", [])),
        "warnings": warnings,
    }

    cacheable = bool(result["results"]) or not warnings
    if not skip_cache:
        CACHE.set(cache_key, result, negative=not cacheable)
    return copy.deepcopy(result)


def _health_payload():
    return {
        "status": "ok",
        "service": "search-proxy",
        "version": "2.1",
        "engine": "searxng",
        "searxng_url": SEARXNG_URL,
        "uptime_seconds": round(time.time() - START_TIME, 1),
        "cache": CACHE.snapshot(),
        "stats": _stats_snapshot(),
        "config": {
            "default_engine_priority": list(DEFAULT_ENGINE_PRIORITY),
            "fresh_engine_priority": list(FRESH_ENGINE_PRIORITY),
            "doc_engine_priority": list(DOC_ENGINE_PRIORITY),
            "quality_score_threshold": QUALITY_SCORE_THRESHOLD,
            "fallback_min_results": FALLBACK_MIN_RESULTS,
            "query_expansion": True,
            "semantic_reranking": True,
            "domain_authority": True,
            "content_fetch": True,
            "web_crawl": True,
        },
    }


def _pick_param(params, *names, **kwargs):
    default = kwargs.get("default", "")
    for name in names:
        if name in params:
            value = params[name]
            if isinstance(value, list):
                return value[0] if value else default
            return value
    return default


def _coerce_num(value):
    try:
        num = int(value)
    except (TypeError, ValueError):
        return 10
    return max(1, min(10, num))


class SearchHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        try:
            if args:
                try:
                    message = format % args
                except Exception:
                    message = "{} {}".format(format, " ".join(str(arg) for arg in args))
            else:
                message = str(format)
            sys.stderr.write("[search-proxy] " + message + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    def _json(self, code, data, headers=None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        if headers:
            for key, value in headers.items():
                self.send_header(str(key), str(value))
        self.end_headers()
        self.wfile.write(body)

    def _do_search(self, params):
        query = _normalize_query(str(_pick_param(params, "q", "query", default="")))
        if not query:
            self._json(400, {"error": "missing query parameter"})
            return

        raw_engine = _pick_param(params, "engine", default="")
        try:
            engine = _normalize_engine(raw_engine)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return

        num = _coerce_num(_pick_param(params, "num", "count", "num_results", default=10))
        raw_skip_cache = _pick_param(params, "nocache", "no_cache", "cache_bust", default="")
        skip_cache = str(raw_skip_cache).strip().lower() in {"1", "true", "yes", "on"}

        try:
            result = _search(query, engine or None, num, skip_cache=skip_cache)
        except Exception as exc:
            self._json(502, {"error": str(exc)})
            return

        self._json(
            200,
            result,
            headers={
                "X-Search-Engine": result.get("engine", ""),
                "X-Search-Cache": "bypass" if result.get("cache_bypassed") else ("hit" if result.get("cache_hit") else "miss"),
                "X-Search-Fallback": "1" if result.get("fallback_used") else "0",
                "X-Search-Time-Range": result.get("time_range", ""),
                "X-Search-Profile": result.get("query_profile", ""),
                "X-Search-Quality": str(result.get("quality_score", "")),
            },
        )

    def _do_fetch(self, params):
        """Fetch and extract clean content from a URL."""
        url = _pick_param(params, "url", default="")
        if not url:
            self._json(400, {"error": "missing url parameter"})
            return

        max_length = 0
        try:
            max_length = int(_pick_param(params, "max_length", default="10000"))
        except (TypeError, ValueError):
            max_length = 10000

        _inc_stat("fetch_requests")
        started = time.time()
        try:
            content = _fetch_url(url)
            if max_length > 0 and len(content) > max_length:
                content = content[:max_length] + "\n\n... [truncated]"
            self._json(200, {
                "url": url,
                "content": content,
                "length": len(content),
                "elapsed_ms": int((time.time() - started) * 1000),
            })
        except Exception as exc:
            self._json(502, {
                "url": url,
                "error": str(exc),
                "elapsed_ms": int((time.time() - started) * 1000),
            })

    def _do_crawl(self, params):
        """Crawl a URL and extract links."""
        url = _pick_param(params, "url", default="")
        if not url:
            self._json(400, {"error": "missing url parameter"})
            return

        depth = 0
        try:
            depth = int(_pick_param(params, "depth", default="1"))
        except (TypeError, ValueError):
            depth = 1
        depth = max(1, min(depth, CRAWL_MAX_DEPTH))

        _inc_stat("crawl_requests")
        started = time.time()

        try:
            html = _download_html(url, timeout=FETCH_TIMEOUT)
            links = _extract_links(html, url)

            # Deduplicate and limit
            seen = set()
            unique_links = []
            for link in links:
                if link["url"] not in seen:
                    seen.add(link["url"])
                    unique_links.append(link)
                    if len(unique_links) >= CRAWL_MAX_LINKS:
                        break

            self._json(200, {
                "url": url,
                "depth": depth,
                "links": unique_links,
                "total_links": len(unique_links),
                "elapsed_ms": int((time.time() - started) * 1000),
            })
        except Exception as exc:
            self._json(502, {
                "url": url,
                "error": str(exc),
                "elapsed_ms": int((time.time() - started) * 1000),
            })

    def _do_batch(self, items):
        """Process batch operations."""
        if not isinstance(items, list):
            self._json(400, {"error": "batch requires a JSON array"})
            return

        if len(items) > BATCH_MAX_ITEMS:
            self._json(400, {"error": "max {} items per batch".format(BATCH_MAX_ITEMS)})
            return

        results = []
        for item in items:
            if not isinstance(item, dict):
                results.append({"error": "each item must be a JSON object"})
                continue

            action = item.get("action", "")
            if action == "fetch":
                url = item.get("url", "")
                if not url:
                    results.append({"action": "fetch", "error": "missing url"})
                    continue
                try:
                    content = _fetch_url(url)
                    max_length = item.get("max_length", 10000)
                    if len(content) > max_length:
                        content = content[:max_length] + "\n\n... [truncated]"
                    results.append({
                        "action": "fetch",
                        "url": url,
                        "content": content,
                        "length": len(content),
                    })
                except Exception as exc:
                    results.append({"action": "fetch", "url": url, "error": str(exc)})
            elif action == "crawl":
                url = item.get("url", "")
                if not url:
                    results.append({"action": "crawl", "error": "missing url"})
                    continue
                try:
                    html = _download_html(url, timeout=FETCH_TIMEOUT)
                    links = _extract_links(html, url)
                    seen = set()
                    unique = []
                    for link in links:
                        if link["url"] not in seen:
                            seen.add(link["url"])
                            unique.append(link)
                            if len(unique) >= CRAWL_MAX_LINKS:
                                break
                    results.append({
                        "action": "crawl",
                        "url": url,
                        "links": unique,
                        "total_links": len(unique),
                    })
                except Exception as exc:
                    results.append({"action": "crawl", "url": url, "error": str(exc)})
            elif action == "search":
                query = item.get("q", item.get("query", ""))
                if not query:
                    results.append({"action": "search", "error": "missing query"})
                    continue
                try:
                    result = _search(query, item.get("engine"), item.get("num", 5))
                    results.append({"action": "search", **result})
                except Exception as exc:
                    results.append({"action": "search", "error": str(exc)})
            else:
                results.append({"action": action, "error": "unknown action: {}".format(action)})

        self._json(200, {"batch_size": len(results), "results": results})

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/health":
            self._json(200, _health_payload())
            return
        if parsed.path == "/metrics":
            self._json(200, _health_payload())
            return
        if parsed.path == "/search":
            params = urllib.parse.parse_qs(parsed.query)
            self._do_search(params)
            return
        if parsed.path == "/fetch":
            params = urllib.parse.parse_qs(parsed.query)
            self._do_fetch(params)
            return
        if parsed.path == "/crawl":
            params = urllib.parse.parse_qs(parsed.query)
            self._do_crawl(params)
            return
        self._json(404, {"error": "use /search?q=QUERY, /fetch?url=URL, /crawl?url=URL"})

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b"{}"
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            self._json(400, {"error": "invalid JSON"})
            return

        if isinstance(data, list):
            self._do_batch(data)
            return

        if isinstance(data, dict):
            action = data.get("action", "")
            if action == "batch" and isinstance(data.get("items"), list):
                self._do_batch(data["items"])
                return
            # Fall through to search
            self._do_search(data)
            return

        self._json(400, {"error": "expected JSON object or array"})

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()


class SearchHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    server = SearchHTTPServer((HOST, PORT), SearchHandler)
    print("[search-proxy] listening on {}:{}".format(HOST, PORT))
    print("[search-proxy] backend: SearXNG at {}".format(SEARXNG_URL))
    print("[search-proxy] cache: ttl={}s negative_ttl={}s max_items={}".format(
        CACHE_TTL_SECONDS, NEGATIVE_CACHE_TTL_SECONDS, CACHE_MAX_ITEMS))
    print("[search-proxy] engine priority: default={} fresh={} docs={} quality={}".format(
        ", ".join(DEFAULT_ENGINE_PRIORITY) or "duckduckgo",
        ", ".join(FRESH_ENGINE_PRIORITY) or "duckduckgo",
        ", ".join(DOC_ENGINE_PRIORITY) or "duckduckgo",
        QUALITY_SCORE_THRESHOLD))
    print("[search-proxy] features: query_expansion, semantic_reranking, domain_authority, content_fetch, web_crawl, batch")
    print("[search-proxy] test: curl http://127.0.0.1:{}/search?q=test".format(PORT))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
