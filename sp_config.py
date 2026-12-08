"""search-proxy v3 configuration. Values come from environment variables. Python 3.6 compatible."""
import os

VERSION = "3.0"


def _env(name, default):
    return os.environ.get(name, default)


def _csv(name, default):
    return tuple(item.strip() for item in _env(name, default).split(",") if item.strip())


def _intervals(name, default):
    result = {}
    for item in _csv(name, default):
        key, _, value = item.rpartition(":")
        try:
            result[key.strip()] = float(value)
        except ValueError:
            continue
    return result


HOST = _env("SEARCH_HOST", "127.0.0.1")
PORT = int(_env("SEARCH_PORT", "8899"))
SEARXNG_URL = _env("SEARXNG_URL", "http://127.0.0.1:8080/search")
PROXY_USER_AGENT = "SearchProxy/" + VERSION
BROWSER_USER_AGENT = _env(
    "FETCH_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36",
)
SEARCH_TIMEOUT = float(_env("SEARCH_TIMEOUT", "12"))
FETCH_TIMEOUT = float(_env("FETCH_TIMEOUT", "12"))
FETCH_MAX_BYTES = int(_env("FETCH_MAX_BYTES", str(4 * 1024 * 1024)))
MAX_CONCURRENT_SEARCHES = int(_env("SEARCH_MAX_CONCURRENT", "4"))
MAX_CONCURRENT_FETCHES = int(_env("FETCH_MAX_CONCURRENT", "4"))
MAX_BODY_BYTES = 65536
CACHE_TTL_SECONDS = int(_env("SEARCH_CACHE_TTL_SECONDS", "600"))
NEGATIVE_CACHE_TTL_SECONDS = int(_env("SEARCH_CACHE_NEGATIVE_TTL_SECONDS", "30"))
STALE_CACHE_TTL_SECONDS = int(_env("SEARCH_STALE_CACHE_TTL_SECONDS", "86400"))
CACHE_MAX_ITEMS = int(_env("SEARCH_CACHE_MAX_ITEMS", "500"))
FALLBACK_MIN_RESULTS = max(1, int(_env("SEARCH_FALLBACK_MIN_RESULTS", "3")))
CRAWL_MAX_LINKS = int(_env("CRAWL_MAX_LINKS", "50"))
BATCH_MAX_ITEMS = int(_env("BATCH_MAX_ITEMS", "10"))
SEARCH_LANGUAGE = _env("SEARCH_LANGUAGE", "all")

# Engine groups. One SearXNG request queries a whole group; SearXNG merges the results.
GROUP_EN = _csv("SEARCH_GROUP_EN", "duckduckgo web,keenable,yahoo,yandex,swisscows,brave,mojeek")
GROUP_ZH = _csv("SEARCH_GROUP_ZH", "duckduckgo web,keenable,yahoo,yandex,swisscows,360search,sogou,brave")
GROUP_NEWS_EN = _csv("SEARCH_GROUP_NEWS_EN", "bing news,yahoo news,brave.news")
GROUP_NEWS_ZH = _csv("SEARCH_GROUP_NEWS_ZH", "bing news,chinaso news")
GROUP_BACKUP = _csv("SEARCH_GROUP_BACKUP", "privacywall,xprivo,google,duckduckgo,baidu")
VALID_ENGINES = (
    "duckduckgo web", "keenable", "yahoo", "yandex", "swisscows", "privacywall", "xprivo", "360search",
    "mojeek", "brave", "sogou", "bing", "baidu", "google", "duckduckgo", "bing news", "yahoo news",
    "brave.news", "chinaso news",
)
ENGINE_ALIASES = {
    "yh": "yahoo", "yd": "yandex", "360": "360search", "360so": "360search", "mj": "mojeek",
    "mjk": "mojeek", "br": "brave", "sg": "sogou", "bi": "bing", "bd": "baidu", "go": "google",
    "ddg": "duckduckgo web", "duck": "duckduckgo web", "bing_news": "bing news", "brave_news": "brave.news",
    "ddgw": "duckduckgo web", "duckduckgo_web": "duckduckgo web", "kn": "keenable", "sc": "swisscows",
    "pw": "privacywall", "xp": "xprivo", "yhn": "yahoo news", "yahoo_news": "yahoo news", "cn": "chinaso news",
}
# Engines that rate-limit quickly get a minimum gap (seconds) between uses.
ENGINE_MIN_INTERVAL = _intervals("SEARCH_ENGINE_MIN_INTERVAL", "brave:20,brave.news:20,mojeek:20,sogou:30")
BLOCK_COOLDOWN_BASE = int(_env("SEARCH_BLOCK_COOLDOWN_BASE", "600"))
BLOCK_COOLDOWN_MAX = int(_env("SEARCH_BLOCK_COOLDOWN_MAX", "21600"))
ERROR_COOLDOWN_BASE = int(_env("SEARCH_ERROR_COOLDOWN_BASE", "120"))
ERROR_COOLDOWN_MAX = int(_env("SEARCH_ERROR_COOLDOWN_MAX", "1800"))
TIMEOUT_COOLDOWN_BASE = int(_env("SEARCH_TIMEOUT_COOLDOWN_BASE", "30"))
TIMEOUT_COOLDOWN_MAX = int(_env("SEARCH_TIMEOUT_COOLDOWN_MAX", "600"))
SUSPENDED_COOLDOWN = int(_env("SEARCH_SUSPENDED_COOLDOWN", "60"))
EMPTY_STREAK_LIMIT = int(_env("SEARCH_EMPTY_STREAK_LIMIT", "5"))
EMPTY_COOLDOWN = int(_env("SEARCH_EMPTY_COOLDOWN", "600"))

# Query hints. English hints match whole words; Chinese hints match substrings.
POLICY_HINTS_EN = ("government", "regulation", "regulations", "policy", "policies", "law", "laws",
                   "statute", "legislation", "ordinance")
POLICY_HINTS_ZH = ("政策", "条例", "办法", "通知", "实施细则", "规定", "人社", "医保", "社保", "失业保险",
                   "养老金", "公积金", "个税", "个人所得税", "税务", "财政部", "发改委", "国务院", "政府")
DOC_HINTS_EN = ("docs", "documentation", "api", "reference", "manual", "github", "sdk", "spec",
                "specification", "mcp", "cli", "readme", "changelog", "release notes")
DOC_HINTS_ZH = ("文档", "接口", "手册", "教程", "参考", "示例", "配置")
FRESH_HINTS_EN = ("latest", "news", "today", "breaking", "recent", "yesterday", "this week", "release",
                  "released", "launch", "launched", "announced", "announcement", "price", "stock", "earnings")
FRESH_HINTS_ZH = ("最新", "最近", "今天", "今日", "昨天", "本周", "实时", "新闻", "消息", "发布", "上线",
                  "官宣", "股价", "行情")
DAY_HINTS_EN = ("today", "breaking", "past 24 hours", "last 24 hours")
DAY_HINTS_ZH = ("今天", "今日", "实时", "刚刚", "24小时")
WEEK_HINTS_EN = ("this week", "past week", "last week")
WEEK_HINTS_ZH = ("本周", "这周", "近一周", "最近一周")
MONTH_HINTS_EN = ("this month", "past month", "last month")
MONTH_HINTS_ZH = ("本月", "近一个月", "最近一个月")

# Ranking tables. Authority values are mapped to a bounded bonus in sp_rank.
DOMAIN_AUTHORITY = {
    "github.com": 5.0, "docs.github.com": 4.5, "anthropic.com": 5.0, "openai.com": 5.0,
    "developers.openai.com": 5.5, "platform.openai.com": 5.0, "docs.anthropic.com": 5.5,
    "docs.claude.com": 5.5, "code.claude.com": 5.5, "platform.claude.com": 5.5, "support.claude.com": 4.5,
    "modelcontextprotocol.io": 5.0, "google.com": 4.5, "microsoft.com": 4.5, "aws.amazon.com": 4.5,
    "developer.mozilla.org": 5.0, "stackoverflow.com": 4.0, "reddit.com": 3.5, "wikipedia.org": 4.5,
    "arxiv.org": 5.0, "huggingface.co": 4.5, "qwen.ai": 5.0, "alibabacloud.com": 4.0, "aliyun.com": 4.0,
    "npmjs.com": 3.5, "pypi.org": 4.0, "docs.rs": 4.5, "rust-lang.org": 4.5, "go.dev": 4.5,
    "python.org": 4.5, "nodejs.org": 4.5, "docker.com": 4.5, "kubernetes.io": 4.5, "news.cn": 4.5,
    "xinhuanet.com": 4.5, "people.com.cn": 4.5, "cctv.com": 4.0, "gov.cn": 5.5, "stanford.edu": 5.0,
    "tsinghua.edu.cn": 4.5, "iflytek.com": 4.5, "xfyun.cn": 4.5,
}
DOMAIN_PENALTIES = {
    "bendibao.com": -1.0, "m12333.cn": -1.0, "baike.baidu.com": -0.8, "zhihu.com": -0.5,
    "csdn.net": -0.5, "toutiao.com": -0.5, "sohu.com": -0.3, "sina.cn": -0.3, "douyin.com": -1.0,
}
