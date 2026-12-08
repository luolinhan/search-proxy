"""Result merging and reranking. Python 3.6 compatible."""
import datetime
import re
import urllib.parse
from collections import OrderedDict

import sp_config as C
import sp_query as Q

TRACKING_PARAMS = {
    "fbclid", "gclid", "igshid", "mc_cid", "mc_eid", "ref", "source", "spm", "utm_campaign",
    "utm_content", "utm_medium", "utm_source", "utm_term", "msockid",
}
DOC_PATH_RE = re.compile(r"/(docs?|api|reference|guides?|manual|learn|help|changelog|releases?)(/|$|\.)")
HOME_PATHS = ("", "/", "/index.html", "/index.htm", "/index.shtml")
NEWS_ENGINES = set(C.GROUP_NEWS_EN + C.GROUP_NEWS_ZH)
DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def normalize_url(url):
    raw = (url or "").strip()
    parts = urllib.parse.urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return raw
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in TRACKING_PARAMS]
    path = parts.path.rstrip("/") if parts.path not in ("", "/") else ""
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc.lower(), path,
                                    urllib.parse.urlencode(query), ""))


def host_of(url):
    return urllib.parse.urlsplit(url or "").netloc.casefold().split(":")[0]


def is_official_host(host):
    return host == "gov.cn" or host.endswith(".gov.cn") or host.endswith(".gov") or ".gov." in host


def parse_published(value):
    match = DATE_RE.match(str(value or ""))
    if not match:
        return None
    try:
        return datetime.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


MONTHS = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}
TEXT_DATE_EN_RE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d{2})", re.I)
TEXT_DATE_NUM_RE = re.compile(r"(20\d{2})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
TEXT_AGO_RE = re.compile(r"(\d+)\s*(minutes?|hours?|days?|分钟|小时|天)\s*(ago|前)", re.I)


def text_date(text, today):
    """Date written at the start of a snippet, e.g. 'Nov 6, 2026 ·', '2026年10月23日', '3 days ago'."""
    head = (text or "")[:160]
    try:
        match = TEXT_DATE_EN_RE.search(head)
        if match:
            return datetime.date(int(match.group(3)), MONTHS[match.group(1).lower()[:3]], int(match.group(2)))
        match = TEXT_DATE_NUM_RE.search(head)
        if match:
            return datetime.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        match = TEXT_AGO_RE.search(head)
        if match:
            unit = match.group(2).lower()
            days = int(match.group(1)) if unit.startswith(("day", "天")) else 0
            return today - datetime.timedelta(days=days)
    except (ValueError, KeyError):
        return None
    return None


def _table_lookup(table, host):
    labels = host.split(".")
    for i in range(len(labels) - 1):
        candidate = ".".join(labels[i:])
        if candidate in table:
            return table[candidate]
    return None


def _authority(host):
    value = _table_lookup(C.DOMAIN_AUTHORITY, host)
    bonus = min(2.5, max(0.0, (value - 3.0) * 0.8)) if value is not None else 0.0
    penalty = _table_lookup(C.DOMAIN_PENALTIES, host)
    return bonus + (max(-1.5, penalty) if penalty is not None else 0.0)


def merge(items):
    merged = OrderedDict()
    for item in items:
        url = normalize_url(item.get("url"))
        if not url.startswith(("http://", "https://")):
            continue
        key = url.casefold()
        if key in merged:
            current = merged[key]
            current["engines"] += [e for e in item.get("engines") or [] if e not in current["engines"]]
            current["sx_score"] = max(current["sx_score"], item.get("sx_score") or 0.0)
            if len(item.get("snippet") or "") > len(current["snippet"]):
                current["snippet"] = item.get("snippet") or ""
            current["published"] = current["published"] or item.get("published")
            continue
        merged[key] = {
            "title": item.get("title") or "", "url": url, "snippet": item.get("snippet") or "",
            "engines": list(item.get("engines") or []), "sx_score": item.get("sx_score") or 0.0,
            "published": item.get("published"),
        }
    return list(merged.values())


def _score(terms, profile, fresh, item, max_sx, today):
    host = host_of(item["url"])
    path = urllib.parse.urlsplit(item["url"]).path.casefold()
    title_cov = Q.coverage(terms, item["title"])
    snippet_cov = Q.coverage(terms, item["snippet"])
    url_cov = Q.coverage(terms, host + " " + urllib.parse.unquote(path))
    relevance = 5.0 * title_cov + 2.5 * snippet_cov + 1.0 * url_cov
    score = relevance
    score += min(3.0, 1.2 * (len(item["engines"]) - 1))
    score += 2.0 * item["sx_score"] / max_sx if max_sx > 0 else 0.0
    score += _authority(host)
    if profile == "policy":
        if is_official_host(host):
            score += 3.0
        if path in HOME_PATHS:
            score -= 4.0
    elif profile == "docs" and DOC_PATH_RE.search(path):
        score += 1.0
    if fresh and any(e in NEWS_ENGINES for e in item["engines"]):
        score += 0.8
    if not item.get("published"):
        item["published"] = text_date(item["snippet"], today) or text_date(item["title"], today)
    published = item.get("published")
    if published and published <= today:
        age = (today - published).days
        if fresh:
            score += (2.0 if age <= 2 else 1.5 if age <= 7 else 1.0 if age <= 30 else 0.4 if age <= 90
                      else -1.0 if age > 365 else -0.5 if age > 180 else 0.0)
        elif 0 <= age <= 30:
            score += 0.3
    return score, relevance, max(title_cov, snippet_cov)


def rank(query, profile, fresh, items, limit):
    """Return (results, top_score, quality). quality = average term coverage of the top 5, 0-100."""
    terms = Q.query_terms(query)
    merged = merge(items)
    max_sx = max([m["sx_score"] for m in merged] or [0.0])
    today = datetime.date.today()
    scored = []
    for index, item in enumerate(merged):
        score, relevance, cov = _score(terms, profile, fresh, item, max_sx, today)
        scored.append([score, index, relevance, cov, item])
    relevant = [row for row in scored if row[2] > 0]
    if terms and len(relevant) >= min(limit, C.FALLBACK_MIN_RESULTS):
        scored = relevant
    scored.sort(key=lambda row: (-row[0], row[1]))
    seen_hosts = {}
    for row in scored:
        host = host_of(row[4]["url"])
        row[0] -= 1.0 * seen_hosts.get(host, 0)
        seen_hosts[host] = seen_hosts.get(host, 0) + 1
    scored.sort(key=lambda row: (-row[0], row[1]))
    results = []
    for score, _, _, _, item in scored[:limit]:
        published = item.get("published")
        results.append({
            "title": item["title"], "url": item["url"], "snippet": item["snippet"],
            "engine": item["engines"][0] if item["engines"] else "", "engines": item["engines"],
            "published": published.isoformat() if published else "", "score": round(score, 2),
        })
    top = scored[:5]
    quality = round(100.0 * sum(row[3] for row in top) / len(top), 1) if top else 0.0
    return results, (round(scored[0][0], 2) if scored else 0.0), quality
