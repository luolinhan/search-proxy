"""Search orchestration: one aggregated SearXNG call per engine group, fallback, rerank, cache."""
import copy
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import sp_config as C
import sp_engines as E
import sp_query as Q
import sp_rank as R
from sp_cache import TTLCache

CACHE = TTLCache(C.CACHE_TTL_SECONDS, C.NEGATIVE_CACHE_TTL_SECONDS, C.CACHE_MAX_ITEMS)
STALE_CACHE = TTLCache(C.STALE_CACHE_TTL_SECONDS, C.STALE_CACHE_TTL_SECONDS, C.CACHE_MAX_ITEMS)
_SEARCH_SEM = threading.BoundedSemaphore(C.MAX_CONCURRENT_SEARCHES)
_STAT_LOCK = threading.Lock()
STATS = {"search_requests": 0, "backend_calls": 0, "backend_errors": 0, "fallback_requests": 0,
         "official_retries": 0, "time_range_relaxed": 0, "stale_cache_hits": 0, "empty_results": 0,
         "fetch_requests": 0, "crawl_requests": 0}
TIME_RANGES = ("day", "week", "month", "year")


def inc(name, value=1):
    with _STAT_LOCK:
        STATS[name] = STATS.get(name, 0) + value


def stats_snapshot():
    with _STAT_LOCK:
        return dict(STATS)


def normalize_engine(value):
    engine = str(value or "").strip().lower()
    if engine in ("", "auto", "default", "balanced"):
        return ""
    engine = C.ENGINE_ALIASES.get(engine, engine)
    if engine in C.VALID_ENGINES:
        return engine
    raise ValueError("unsupported engine: " + str(value))


def searxng_call(query, engines, time_range=None):
    params = {"q": query, "format": "json", "engines": ",".join(engines), "safesearch": "0",
              "language": C.SEARCH_LANGUAGE}
    if time_range:
        params["time_range"] = time_range
    request = urllib.request.Request(C.SEARXNG_URL + "?" + urllib.parse.urlencode(params), headers={
        "User-Agent": C.PROXY_USER_AGENT, "X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"})
    inc("backend_calls")
    with _SEARCH_SEM:
        E.mark_used(engines)
        try:
            with urllib.request.urlopen(request, timeout=C.SEARCH_TIMEOUT) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError("SearXNG HTTP error {}".format(exc.code))
    items, contributions = [], {}
    for row in data.get("results") or []:
        names = [str(e) for e in (row.get("engines") or [row.get("engine")]) if e]
        for name in names:
            contributions[name] = contributions.get(name, 0) + 1
        items.append({"title": row.get("title") or "", "url": row.get("url") or "",
                      "snippet": row.get("content") or "", "engines": names,
                      "sx_score": float(row.get("score") or 0.0),
                      "published": R.parse_published(row.get("publishedDate"))})
    unresponsive = data.get("unresponsive_engines") or []
    E.record(engines, contributions, unresponsive)
    return items, contributions, unresponsive


def _finish(result, num, started, cache_hit=False, stale=False, bypass=False):
    output = copy.deepcopy(result)
    output["results"] = output.get("results", [])[:num]
    output["total"] = len(output["results"])
    output.update(cache_hit=cache_hit, stale_cache_hit=stale, cache_bypassed=bypass,
                  latency_ms=int((time.time() - started) * 1000))
    return output


def search(query, engine=None, num=10, skip_cache=False, time_range=None):
    started = time.time()
    q = Q.normalize_query(query)
    requested = normalize_engine(engine)
    profile, fresh = Q.query_profile(q), Q.is_fresh(q)
    tr = time_range if time_range in TIME_RANGES else Q.query_time_range(q)
    lang = "zh" if Q.has_cjk(q) else "en"
    key = "\0".join([q.casefold(), requested, profile, tr or "", lang])
    inc("search_requests")
    if not skip_cache:
        cached = CACHE.get(key)
        if cached is not None:
            return _finish(cached, num, started, cache_hit=True)
    state = {"pool": [], "contrib": {}, "unresponsive": {}, "attempted": [], "warnings": []}

    def run(engines, text, trange):
        try:
            items, contrib, unresponsive = searxng_call(text, engines, trange)
        except Exception as exc:  # noqa: BLE001 - report and keep going with other attempts
            inc("backend_errors")
            state["warnings"].append("searxng error: {}".format(exc))
            return False
        state["attempted"] += [e for e in engines if e not in state["attempted"]]
        state["pool"] += items
        for name, count in contrib.items():
            state["contrib"][name] = state["contrib"].get(name, 0) + count
        for item in unresponsive:
            if isinstance(item, (list, tuple)) and len(item) > 1:
                state["unresponsive"][str(item[0])] = str(item[1])
        return True

    if requested:
        primary = [requested]
    else:
        group = list(C.GROUP_ZH if lang == "zh" else C.GROUP_EN)
        if fresh or profile == "fresh":
            group += [e for e in (C.GROUP_NEWS_ZH if lang == "zh" else C.GROUP_NEWS_EN) if e not in group]
        primary = E.select(group)
        if not primary:
            primary = group
            state["warnings"].append("all primary engines cooling down; forcing retry")
    unpaced = [e for e in primary if e not in C.ENGINE_MIN_INTERVAL] or primary
    run(primary, q, tr)
    if tr and len(R.merge(state["pool"])) < C.FALLBACK_MIN_RESULTS:
        inc("time_range_relaxed")
        state["warnings"].append("relaxed time_range={} to all-time".format(tr))
        tr = None
        run(unpaced, q, None)
    fallback_used = False
    if not requested and len(R.merge(state["pool"])) < C.FALLBACK_MIN_RESULTS:
        other = C.GROUP_EN if lang == "zh" else C.GROUP_ZH
        backup = E.select([e for e in list(other) + list(C.GROUP_BACKUP) if e not in state["attempted"]])
        if backup:
            fallback_used = True
            inc("fallback_requests")
            state["warnings"].append("fallback engines: " + ",".join(backup))
            run(backup, q, None)
    if (profile == "policy" and lang == "zh" and not requested and
            not any(R.is_official_host(R.host_of(i["url"])) for i in state["pool"])):
        inc("official_retries")
        if run(unpaced, q + " site:gov.cn", None):
            state["warnings"].append("official-source retry with site:gov.cn")
    ranked, top_score, quality = R.rank(q, profile, fresh, state["pool"], 10)
    contrib = state["contrib"]
    result = {
        "query": query, "query_normalized": q, "query_profile": profile, "language": lang,
        "time_range": tr or "", "engine": "+".join(sorted(contrib, key=lambda e: -contrib[e])) or requested,
        "engines_used": contrib, "attempted_engines": state["attempted"],
        "unresponsive_engines": ["{}: {}".format(k, v) for k, v in state["unresponsive"].items()],
        "fallback_used": fallback_used, "top_score": top_score, "quality_score": quality,
        "results": ranked, "warnings": state["warnings"][:6], "version": C.VERSION,
    }
    sys.stderr.write("[search] profile={} lang={} tr={} attempted={} contributed={} unresponsive={} n={} "
                     "quality={} latency={}ms\n".format(
                         profile, lang, tr or "-", ",".join(state["attempted"]),
                         ",".join("{}:{}".format(k, v) for k, v in contrib.items()) or "-",
                         ",".join(state["unresponsive"]) or "-", len(ranked), quality,
                         int((time.time() - started) * 1000)))
    if ranked:
        if not skip_cache:
            CACHE.set(key, result)
        STALE_CACHE.set(key, result)
        return _finish(result, num, started, bypass=skip_cache)
    inc("empty_results")
    stale = STALE_CACHE.get(key)
    if stale is not None:
        inc("stale_cache_hits")
        stale["warnings"] = ["returned stale last-good results; live search returned nothing"] + stale.get("warnings", [])[:5]
        return _finish(stale, num, started, stale=True, bypass=skip_cache)
    if not skip_cache:
        CACHE.set(key, result, negative=True)
    return _finish(result, num, started, bypass=skip_cache)
