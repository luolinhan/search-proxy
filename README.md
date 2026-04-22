# Search Proxy

Threaded search proxy service backed by SearXNG. Provides web search, content fetch, web crawling, and batch operations for AI agents.

## Features

- **Multi-engine search**: Google, DuckDuckGo with automatic fallback
- **Semantic reranking**: Domain authority, title position, snippet richness, freshness, host diversity
- **Query expansion**: Auto-expand short queries with built-in synonym dictionary
- **Content fetch**: `/fetch` endpoint extracts clean text/markdown from any URL
- **Web crawling**: `/crawl` endpoint extracts all links from a page
- **Batch operations**: POST `/` with JSON array for mixed search/fetch/crawl
- **TTL caching**: Configurable cache with negative cache support
- **Zero external dependencies**: Pure Python 3.6+ stdlib

## Quick Start

```bash
python3 search_proxy.py
```

Default: listens on `0.0.0.0:8899`, connects to SearXNG at `http://127.0.0.1:8080/search`.

## API

### Search

```
GET  /search?q=QUERY&engine=google&num=5
POST /search  {"q": "QUERY", "engine": "google", "num": 5}
```

### Content Fetch

```
GET /fetch?url=URL&max_length=10000
```

### Web Crawl

```
GET /crawl?url=URL&depth=1
```

### Batch

```
POST /  [{"action": "search", "q": "query", "num": 5}, {"action": "fetch", "url": "URL"}]
```

### Health

```
GET /health
GET /metrics
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `SEARCH_HOST` | `0.0.0.0` | Bind address |
| `SEARCH_PORT` | `8899` | Bind port |
| `SEARXNG_URL` | `http://127.0.0.1:8080/search` | SearXNG backend URL |
| `SEARCH_ENGINE_PRIORITY` | `google,duckduckgo` | Default engine order |
| `SEARCH_CACHE_TTL_SECONDS` | `120` | Cache TTL |
| `FETCH_TIMEOUT` | `10` | Fetch/crawl timeout |
| `CRAWL_MAX_DEPTH` | `2` | Max crawl depth |
| `BATCH_MAX_ITEMS` | `10` | Max batch items |

## systemd

```ini
[Unit]
Description=Search Proxy Service
After=network-online.target

[Service]
Type=simple
User=admin
WorkingDirectory=/home/admin/search-proxy
ExecStart=/usr/bin/python3 -u /home/admin/search-proxy/search_proxy.py
Restart=always

[Install]
WantedBy=multi-user.target
```
