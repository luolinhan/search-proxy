#!/usr/bin/env python3
"""Fixed-query evaluation for search-proxy. Python 3.6 compatible, stdlib only.

Usage: python3 eval_search.py [BASE_URL] [--delay SECONDS] [--json OUT]
Each case passes when an expected domain appears in the top 5, or when enough
top-5 results contain every required keyword group.
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request

CASES = [
    # (query, expected host regex or None, keyword groups, min keyword hits in top 5)
    ("openai api docs", r"(developers|platform)\.openai\.com", [], 0),
    ("how to check python version", None, [["python"], ["version", "版本"]], 3),
    ("how to know python version", None, [["python"], ["version", "版本"]], 3),
    ("openclaw github", r"github\.com", [["openclaw"]], 3),
    ("Claude Code MCP documentation", r"(code|docs|platform)\.claude\.com|docs\.anthropic\.com", [], 0),
    ("rust tokio select macro", r"docs\.rs|tokio\.rs", [["select"]], 2),
    ("SearXNG use_default_settings keep_only", r"docs\.searxng\.org|github\.com", [], 0),
    ("海南 失业保险金 通知", r"gov\.cn", [["失业保险"]], 3),
    ("个人所得税 专项附加扣除 标准", r"gov\.cn", [["扣除"]], 3),
    ("科大讯飞 星火X2 发布", None, [["星火"]], 3),
    ("通义千问 Qwen3.6 开源", None, [["qwen", "千问"]], 3),
    ("Docker compose healthcheck 示例", None, [["healthcheck", "健康检查"]], 3),
]


def run_case(base, query):
    url = base.rstrip("/") + "/search?" + urllib.parse.urlencode({"q": query, "num": 5, "nocache": 1})
    started = time.time()
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "search-eval/1.0"}), timeout=40) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data, int((time.time() - started) * 1000)


def judge(results, host_re, groups, min_hits):
    top = results[:5]
    host_ok = False
    if host_re:
        host_ok = any(re.search(host_re, urllib.parse.urlsplit(r.get("url") or "").netloc) for r in top)
    hits = 0
    for r in top:
        text = ((r.get("title") or "") + " " + (r.get("snippet") or "")).casefold()
        if groups and all(any(k.casefold() in text for k in group) for group in groups):
            hits += 1
    kw_ok = bool(groups) and hits >= min_hits
    if host_re and groups:
        passed = host_ok and kw_ok
    else:
        passed = host_ok or kw_ok
    return passed, host_ok, hits


def main():
    args = sys.argv[1:]
    base = "http://127.0.0.1:8899"
    delay = 2.0
    out = None
    while args:
        arg = args.pop(0)
        if arg == "--delay":
            delay = float(args.pop(0))
        elif arg == "--json":
            out = args.pop(0)
        else:
            base = arg
    rows = []
    for query, host_re, groups, min_hits in CASES:
        try:
            data, ms = run_case(base, query)
            results = data.get("results") or []
            passed, host_ok, hits = judge(results, host_re, groups, min_hits)
            row = {
                "query": query, "passed": passed, "host_ok": host_ok, "kw_hits": hits,
                "n": len(results), "ms": ms, "profile": data.get("query_profile"),
                "time_range": data.get("time_range"), "engines": data.get("attempted_engines") or data.get("engines_used"),
                "top": [urllib.parse.urlsplit(r.get("url") or "").netloc for r in results[:5]],
            }
        except Exception as exc:
            row = {"query": query, "passed": False, "error": str(exc)[:160], "ms": 0, "n": 0}
        rows.append(row)
        print("%-4s %-40s n=%-2s %5sms profile=%-7s tr=%-4s kw=%s eng=%s top=%s" % (
            "PASS" if row["passed"] else "FAIL", query[:40], row.get("n"), row.get("ms"), row.get("profile") or "-",
            row.get("time_range") or "-", row.get("kw_hits", "-"), row.get("engines") or row.get("error"), row.get("top", [])[:3]))
        sys.stdout.flush()
        time.sleep(delay)
    passed = sum(1 for r in rows if r["passed"])
    latencies = sorted(r["ms"] for r in rows if r.get("ms"))
    median = latencies[len(latencies) // 2] if latencies else 0
    print("SUMMARY pass=%d/%d median_ms=%d max_ms=%d empty=%d" % (
        passed, len(rows), median, latencies[-1] if latencies else 0, sum(1 for r in rows if not r.get("n"))))
    if out:
        with open(out, "w") as fh:
            json.dump(rows, fh, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
