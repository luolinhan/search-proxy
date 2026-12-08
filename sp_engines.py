"""Per-engine health: cooldown with exponential backoff, minimum use interval, health summary."""
import threading
import time

import sp_config as C

_LOCK = threading.Lock()
_STATE = {}
BLOCK_MARKERS = ("captcha", "access denied", "too many requests", "forbidden", "403", "429", "cloudflare")


def _state(engine):
    return _STATE.setdefault(engine, {
        "level": 0, "cooldown_until": 0.0, "last_used": 0.0, "empty_streak": 0,
        "successes": 0, "failures": 0,
    })


def available(engine, now=None):
    now = now or time.time()
    with _LOCK:
        state = _STATE.get(engine)
        if not state:
            return True
        if state["cooldown_until"] > now:
            return False
        interval = C.ENGINE_MIN_INTERVAL.get(engine, 0)
        return not (interval and now - state["last_used"] < interval)


def select(candidates):
    now = time.time()
    chosen = []
    for engine in candidates:
        if engine not in chosen and available(engine, now):
            chosen.append(engine)
    return chosen


def mark_used(engines):
    now = time.time()
    with _LOCK:
        for engine in engines:
            _state(engine)["last_used"] = now


def _unresponsive_map(unresponsive):
    result = {}
    for item in unresponsive or []:
        if isinstance(item, (list, tuple)) and item:
            result[str(item[0])] = str(item[1]) if len(item) > 1 else ""
    return result


def record(selected, contributions, unresponsive):
    """Update state after one SearXNG call. contributions maps engine -> result count."""
    now = time.time()
    errors = _unresponsive_map(unresponsive)
    any_results = any(contributions.values())
    with _LOCK:
        for engine in selected:
            state = _state(engine)
            if contributions.get(engine):
                state.update(level=0, cooldown_until=0.0, empty_streak=0, last_success=now,
                             last_result_count=contributions[engine])
                state["successes"] += 1
            elif engine in errors:
                message = errors[engine]
                lower = message.lower()
                blocked = any(marker in lower for marker in BLOCK_MARKERS)
                if lower.startswith("suspended"):
                    # SearXNG already suspended the engine and answers instantly; just skip it briefly.
                    kind, cooldown = ("blocked" if blocked else "suspended"), C.SUSPENDED_COOLDOWN
                else:
                    state["level"] = min(state["level"] + 1, 8)
                    if blocked:
                        kind, base, cap = "blocked", C.BLOCK_COOLDOWN_BASE, C.BLOCK_COOLDOWN_MAX
                    elif "timeout" in lower:
                        kind, base, cap = "timeout", C.TIMEOUT_COOLDOWN_BASE, C.TIMEOUT_COOLDOWN_MAX
                    else:
                        kind, base, cap = "error", C.ERROR_COOLDOWN_BASE, C.ERROR_COOLDOWN_MAX
                    cooldown = min(cap, base * (2 ** (state["level"] - 1)))
                state["cooldown_until"] = max(state["cooldown_until"], now + cooldown)
                state.update(last_failure=now, last_error=message[:200], last_failure_kind=kind)
                state["failures"] += 1
            elif any_results:
                # Engine answered without results while others had results: possibly a stale parser.
                state["empty_streak"] += 1
                state["last_empty"] = now
                if state["empty_streak"] >= C.EMPTY_STREAK_LIMIT:
                    state["cooldown_until"] = now + C.EMPTY_COOLDOWN
                    state.update(last_failure=now, last_failure_kind="empty", empty_streak=0,
                                 last_error="no results %d times in a row while other engines had results"
                                 % C.EMPTY_STREAK_LIMIT)
                    state["failures"] += 1


def snapshot():
    now = time.time()
    with _LOCK:
        result = {}
        for engine, state in _STATE.items():
            item = dict(state)
            item["cooldown_remaining_seconds"] = max(0, int(state["cooldown_until"] - now))
            result[engine] = item
        return result


def search_health(primary):
    """ok: at least 2 primary engines usable; degraded: 1; down: none."""
    now = time.time()
    snap = snapshot()
    cooling = [e for e in primary if snap.get(e, {}).get("cooldown_remaining_seconds", 0) > 0]
    recent_ok = [e for e in primary if now - snap.get(e, {}).get("last_success", 0) < 21600]
    usable = len(primary) - len(cooling)
    status = "ok" if usable >= 2 else ("degraded" if usable == 1 else "down")
    return {
        "status": status,
        "primary_engines": list(primary),
        "cooling": cooling,
        "recently_ok": recent_ok,
        "never_used": [e for e in primary if e not in snap],
    }
