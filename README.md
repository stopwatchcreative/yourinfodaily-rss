# yourinfodaily-rss

Auto-generated RSS 2.0 feeds for [YourInfoDaily](https://www.yourinfodaily.com), used by Feedly and other readers.

| Feed | URL |
| --- | --- |
| Everything | https://stopwatchcreative.github.io/yourinfodaily-rss/feed.xml |
| Music | https://stopwatchcreative.github.io/yourinfodaily-rss/music.xml |
| Business | https://stopwatchcreative.github.io/yourinfodaily-rss/business.xml |
| NewsBreak (separate spec) | https://stopwatchcreative.github.io/yourinfodaily-rss/newsbreak.xml |

## How it works

`generate_feed.py` crawls the `/music` and `/blog` listing pages (server-rendered, so no
browser is needed) and pulls the title, permalink, publication date, category and full
article body (YouTube embeds kept) for each post. Each post page is visited once for its
cover image and summary (`og:image` / `og:description`), cached in `meta-cache.json`.
It writes `feed.xml`, `music.xml` and `business.xml`.

A GitHub Actions workflow runs every 3 hours, regenerates the feed, and commits it
only when something has changed. GitHub Pages serves the result.

## Files

| File | Purpose |
| --- | --- |
| `generate_feed.py` | Crawler + RSS generator for the reader feeds |
| `feed.xml`, `music.xml`, `business.xml` | Generated feeds (updated by CI) |
| `meta-cache.json` | Cached cover image + summary per post |
| `build_feed.py` / `newsbreak.xml` | NewsBreak feed (hourly, separate workflow) |
| `.github/workflows/update-feed.yml` | Scheduled job, every 3 hours |
| `requirements.txt` | Python dependencies |
| `.nojekyll` | Tells GitHub Pages to serve files as-is |

## Setup

1. **Settings -> Pages** -> Deploy from a branch -> `main` / `(root)`.
2. **Settings -> Actions -> General** -> Workflow permissions -> *Read and write permissions*.
3. **Actions -> Update YourInfoDaily RSS Feed -> Run workflow** to build the first feed.

## Running locally

```bash
pip install -r requirements.txt
python generate_feed.py
```

## Configuration

Constants at the top of `generate_feed.py`:

- `SECTIONS` - listing pages to crawl
- `FEEDS` - which feeds to write: file name, sections, title, description, item cap
- `MAX_PAGES` - how many listing pages to crawl per section (default 5)

If the blog's HTML ever changes, the crawler exits non-zero and the workflow fails
loudly rather than silently publishing an empty feed.
