"""Query analysis: language, profile, time range and term coverage. Python 3.6 compatible."""
import re

import sp_config as C

_CJK = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
CJK_RE = re.compile("[" + _CJK + "]")
CJK_RUN_RE = re.compile("[" + _CJK + "]+")
WORD_RE = re.compile(r"[a-z0-9][a-z0-9.+#_-]*")
STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "in", "is", "it", "of",
    "on", "or", "the", "to", "what", "when", "where", "which", "who", "why", "with", "do", "does",
    "i", "my", "can", "you", "vs", "this",
}
_HINT_CACHE = {}


def normalize_query(query):
    return re.sub(r"\s+", " ", str(query or "")).strip()[:400]


def has_cjk(text):
    return bool(CJK_RE.search(text or ""))


def _word_pattern(word):
    pattern = _HINT_CACHE.get(word)
    if pattern is None:
        pattern = re.compile(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])")
        _HINT_CACHE[word] = pattern
    return pattern


def has_hint(query_lower, en_hints, zh_hints):
    for hint in zh_hints:
        if hint in query_lower:
            return True
    for hint in en_hints:
        if _word_pattern(hint).search(query_lower):
            return True
    return False


def query_profile(query):
    lower = query.casefold()
    doc_en = has_hint(lower, C.DOC_HINTS_EN, ())
    if has_hint(lower, C.POLICY_HINTS_EN, C.POLICY_HINTS_ZH) and not doc_en:
        return "policy"
    if doc_en or has_hint(lower, (), C.DOC_HINTS_ZH):
        return "docs"
    if has_hint(lower, C.FRESH_HINTS_EN, C.FRESH_HINTS_ZH):
        return "fresh"
    return "general"


def is_fresh(query):
    return has_hint(query.casefold(), C.FRESH_HINTS_EN, C.FRESH_HINTS_ZH)


def query_time_range(query):
    """Only explicit time words set a hard time filter; 'latest' style words only boost freshness."""
    lower = query.casefold()
    if has_hint(lower, C.DAY_HINTS_EN, C.DAY_HINTS_ZH):
        return "day"
    if has_hint(lower, C.WEEK_HINTS_EN, C.WEEK_HINTS_ZH):
        return "week"
    if has_hint(lower, C.MONTH_HINTS_EN, C.MONTH_HINTS_ZH):
        return "month"
    return None


def query_terms(query):
    """Terms used for relevance: English words, and Chinese runs split into character bigrams."""
    lower = query.casefold()
    lower = re.sub(r"\b(site|inurl|intitle|filetype):\S+", " ", lower)
    terms = []
    for run in CJK_RUN_RE.findall(lower):
        if len(run) == 1:
            terms.append(("c", [run]))
        else:
            terms.append(("c", [run[i:i + 2] for i in range(len(run) - 1)]))
    seen = set()
    for word in WORD_RE.findall(CJK_RUN_RE.sub(" ", lower)):
        word = word.strip("._-")
        if not word or word in STOPWORDS or word in seen:
            continue
        if len(word) == 1 and not word.isdigit():
            continue
        seen.add(word)
        terms.append(("w", word))
    return terms


def coverage(terms, text):
    """Share of query terms found in text, 0.0 to 1.0. Short English words must match whole words."""
    if not terms:
        return 0.0
    lower = (text or "").casefold()
    total = 0.0
    for kind, value in terms:
        if kind == "w":
            if len(value) <= 3:
                total += 1.0 if _word_pattern(value).search(lower) else 0.0
            else:
                total += 1.0 if value in lower else 0.0
        else:
            total += sum(1 for gram in value if gram in lower) / float(len(value))
    return total / len(terms)
