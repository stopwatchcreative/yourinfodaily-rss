#!/usr/bin/env python3
"""
Generate RSS 2.0 feeds for YourInfoDaily (Feedly, Inoreader, Flipboard, etc.).

Crawls the server-rendered section listings on https://www.yourinfodaily.com and
writes three feeds with full article content:

    feed.xml      every section (the main feed)
    music.xml     /music only
    business.xml  /blog only (startup funding, business, travel)

Each post page is visited once for its cover image and summary (og:image /
og:description); results are cached in meta-cache.json so later runs only
fetch new posts.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urljoin, urlparse
from xml.sax.saxutils import escape, quoteattr
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

SITE = "https://www.yourinfodaily.com"
PAGES_BASE = "https://stopwatchcreative.github.io/yourinfodaily-rss"
AUTHOR = "YourInfoDaily"
FEED_LANGUAGE = "en-us"
SITE_TZ = ZoneInfo("America/New_York")   # timestamps on the site are Eastern time

# key, listing URL, label
SECTIONS = [
    ("music", f"{SITE}/music", "Music"),
    ("business", f"{SITE}/blog", "Business"),
]

FEEDS = [
    # filename, sections, title, description, link, max items
    ("feed.xml", ["music", "business"], "YourInfoDaily",
     "Music, business and startup funding news from YourInfoDaily.", SITE, 60),
    ("music.xml", ["music"], "YourInfoDaily Music",
     "New releases, videos and artist stories from YourInfoDaily's music desk.", f"{SITE}/music", 50),
    ("business.xml", ["business"], "YourInfoDaily Business",
     "Startup funding rounds, business and money news from YourInfoDaily.", f"{SITE}/blog", 50),
]

MAX_PAGES = 5            # listing pages to crawl per section
CACHE_FILE = "meta-cache.json"
VIDEO_HOSTS = ("youtube.com", "youtube-nocookie.com", "youtu.be", "vimeo.com")
SKIP_IMAGES = ("black_transparent",)   # site logo; never use as article art
TIMEOUT = (10, 30)  # (connect, read) seconds
RETRY_WAITS = (5, 15)
HEADERS = {
    "User-Agent": "yourinfodaily-rss/2.0 (+https://github.com/stopwatchcreative/yourinfodaily-rss)",
    "Accept": "text/html,application/xhtml+xml",
}
IMAGE_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
               "webp": "image/webp", "gif": "image/gif", "avif": "image/avif"}

session = requests.Session()
session.headers.update(HEADERS)


class SiteUnreachable(Exception):
    """The site couldn't be reached; keep the last published feeds."""


def fetch(url: str) -> str:
    """GET a page, retrying timeouts, connection errors and 5xx responses."""
    for wait in (*RETRY_WAITS, None):
        try:
            resp = session.get(url, timeout=TIMEOUT)
            if resp.status_code < 500:
                resp.raise_for_status()
                return resp.text
            error: Exception = requests.HTTPError(f"{resp.status_code} for {url}")
        except (requests.ConnectionError, requests.Timeout) as exc:
            error = exc
        if wait is None:
            raise error
        print(f"retry in {wait}s: {url} ({error})", file=sys.stderr)
        time.sleep(wait)
    raise RuntimeError("unreachable")


def parse_date(raw: str | None) -> datetime | None:
    """Parse the site's <time datetime="2026-08-24 09:44:29"> format."""
    if not raw:
        return None
    raw = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw[:19], fmt).replace(tzinfo=SITE_TZ)
        except ValueError:
            continue
    return None


def clean_content(node, base_url: str) -> str:
    """Absolutize links/images, keep video embeds, strip anything else that runs."""
    for tag in node.find_all(["script", "style", "form", "noscript", "button", "svg"]):
        tag.decompose()
    for frame in node.find_all("iframe"):
        src = urljoin(base_url, frame.get("src") or frame.get("data-src") or "")
        if src and any(h in urlparse(src).netloc for h in VIDEO_HOSTS):
            title = frame.get("title") or ""
            frame.attrs = {"src": src, "width": "560", "height": "315",
                           "frameborder": "0", "allowfullscreen": ""}
            if title:
                frame["title"] = title
        elif src:
            link = node.new_tag("a", href=src)
            link.string = "View the embedded post"
            para = node.new_tag("p")
            para.append(link)
            frame.replace_with(para)
        else:
            frame.decompose()
    # Readers build previews from the opening text, so move the affiliate
    # disclaimer to the end of the article (kept in full, just not first).
    for para in node.find_all("p"):
        if para.get_text(" ", strip=True).startswith("Disclosure:"):
            spacer = para.find_next_sibling("p")
            if spacer is not None and not spacer.get_text(strip=True) and not spacer.find(["img", "iframe"]):
                spacer.decompose()
            node.append(para.extract())
            break
    for a in node.find_all("a", href=True):
        a["href"] = urljoin(base_url, a["href"])
    for img in node.find_all("img"):
        src = img.get("src") or img.get("data-src")
        if not src or any(s in src for s in SKIP_IMAGES):
            img.decompose()
            continue
        img["src"] = urljoin(base_url, src)
    text = node.decode_contents()
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def strip_disclosure(text: str) -> str:
    """Drop the affiliate disclaimer that opens some posts, so previews start with the story."""
    if not text.lstrip().startswith("Disclosure:"):
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    while sentences and (sentences[0].startswith("Disclosure:")
                         or re.search(r"offers change|confirm the terms|commission", sentences[0], re.I)):
        sentences.pop(0)
    return " ".join(sentences)


def summarize(text: str, limit: int = 300) -> str:
    text = strip_disclosure(text).strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 3].rsplit(" ", 1)[0]
    return cut + "..."


def extract_posts(page_html: str, section: str) -> list[dict]:
    soup = BeautifulSoup(page_html, "lxml")
    posts = []

    for article in soup.find_all("article"):
        heading = article.find(class_="art-post-title") or article.find(["h2", "h1"])
        if not heading:
            continue
        link_tag = heading.find("a", href=True) or article.find("a", href=re.compile(r"^/p/(?!t/)"))
        if not link_tag:
            continue

        link = urljoin(SITE, link_tag["href"]).split("#")[0].rstrip("/")
        title = heading.get_text(strip=True)
        if not title:
            continue

        time_tag = article.find("time")
        published = parse_date(time_tag.get("datetime") if time_tag else None)

        categories = []
        for a in article.find_all("a", href=re.compile(r"^/p/t/")):
            label = a.get_text(strip=True).title()
            if label and label not in categories:
                categories.append(label)

        body = article.find(class_="post-body")
        content = clean_content(body, link) if body else ""
        plain = BeautifulSoup(content, "lxml").get_text(" ", strip=True) if content else ""
        first_img = BeautifulSoup(content, "lxml").find("img") if content else None

        posts.append({
            "title": title,
            "link": link,
            "guid": link,
            "section": section,
            "published": published,
            "categories": categories,
            "content": content,
            "summary": summarize(plain) or title,
            "image": first_img["src"] if first_img else None,
        })

    return posts


def crawl_section(listing: str, section: str, limit: int) -> list[dict]:
    seen: set[str] = set()
    posts: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        url = listing if page == 1 else f"{listing}?page={page}"
        try:
            page_html = fetch(url)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise SiteUnreachable(f"could not reach {url}: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            print(f"warn: could not fetch {url}: {exc}", file=sys.stderr)
            break

        new = 0
        for post in extract_posts(page_html, section):
            if post["guid"] in seen:
                continue
            seen.add(post["guid"])
            posts.append(post)
            new += 1
        print(f"{section} page {page}: {new} new post(s)")
        if new == 0 or len(posts) >= limit:
            break
    return posts


def load_cache() -> dict:
    try:
        with open(CACHE_FILE, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def page_meta(url: str) -> dict | None:
    """Cover image and summary from the post page's Open Graph tags."""
    try:
        soup = BeautifulSoup(fetch(url), "lxml")
    except Exception as exc:  # noqa: BLE001 - one bad page shouldn't sink the feed
        print(f"warn: no metadata for {url}: {exc}", file=sys.stderr)
        return None

    def og(name: str) -> str:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        return (tag.get("content") or "").strip() if tag else ""

    image = og("og:image")
    if any(s in image for s in SKIP_IMAGES):
        image = ""
    return {"image": urljoin(url, image) if image else "",
            "description": html.unescape(og("og:description") or og("description"))}


def enrich(posts: list[dict], cache: dict) -> dict:
    fresh = {}
    for post in posts:
        meta = cache.get(post["link"])
        if meta is None:
            meta = page_meta(post["link"])
        if meta is None:
            continue
        fresh[post["link"]] = meta
        if meta.get("image"):
            post["image"] = meta["image"]
        if meta.get("description"):
            post["summary"] = summarize(meta["description"])
    return fresh


def cdata(value: str) -> str:
    return "<![CDATA[" + value.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def image_type(url: str) -> str:
    ext = urlparse(url).path.rsplit(".", 1)[-1].lower()
    return IMAGE_TYPES.get(ext, "image/jpeg")


def build_rss(posts, filename, title, description, link) -> str:
    latest = next((p["published"] for p in posts if p["published"]), None)
    built = latest or datetime.now(timezone.utc)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:media="http://search.yahoo.com/mrss/">',
        "  <channel>",
        f"    <title>{escape(title)}</title>",
        f"    <link>{escape(link)}</link>",
        f"    <description>{escape(description)}</description>",
        f"    <language>{FEED_LANGUAGE}</language>",
        f"    <lastBuildDate>{format_datetime(built)}</lastBuildDate>",
        f"    <pubDate>{format_datetime(built)}</pubDate>",
        "    <generator>yourinfodaily-rss</generator>",
        f'    <atom:link href="{escape(PAGES_BASE + "/" + filename)}" rel="self" type="application/rss+xml"/>',
    ]
    for post in posts:
        lines.append("    <item>")
        lines.append(f"      <title>{escape(post['title'])}</title>")
        lines.append(f"      <link>{escape(post['link'])}</link>")
        lines.append(f'      <guid isPermaLink="true">{escape(post["guid"])}</guid>')
        if post["published"]:
            lines.append(f"      <pubDate>{format_datetime(post['published'])}</pubDate>")
        lines.append(f"      <dc:creator>{escape(AUTHOR)}</dc:creator>")
        for category in post["categories"]:
            lines.append(f"      <category>{escape(category)}</category>")
        lines.append(f"      <description>{cdata(post['summary'])}</description>")
        content = post["content"]
        if post["image"] and post["image"] not in content:
            content = f'<p><img src="{html.escape(post["image"])}" alt=""></p>\n{content}'
        if content:
            lines.append(f"      <content:encoded>{cdata(content)}</content:encoded>")
        if post["image"]:
            url = quoteattr(post["image"])
            kind = quoteattr(image_type(post["image"]))
            lines.append(f"      <media:content url={url} medium=\"image\" type={kind}/>")
            lines.append(f"      <media:thumbnail url={url}/>")
            lines.append(f"      <enclosure url={url} length=\"0\" type={kind}/>")
        lines.append("    </item>")
    lines.append("  </channel>")
    lines.append("</rss>")
    return "\n".join(lines) + "\n"


def sort_key(post: dict) -> datetime:
    return post["published"] or datetime.min.replace(tzinfo=timezone.utc)


def main() -> int:
    limit = max(f[5] for f in FEEDS)
    by_section: dict[str, list[dict]] = {}
    try:
        for key, listing, _label in SECTIONS:
            by_section[key] = crawl_section(listing, key, limit)
    except SiteUnreachable as exc:
        # GoDaddy sometimes drops connections from GitHub's servers. That is not
        # a broken feed, so keep the existing files and finish cleanly.
        print(f"::warning::Site unreachable, kept the existing feeds ({exc})")
        return 0

    empty = [key for key, posts in by_section.items() if not posts]
    if empty:
        print(f"error: no posts found for {', '.join(empty)} - the markup may have changed",
              file=sys.stderr)
        return 1

    # A post listed in two sections belongs to the first one it was found in.
    seen: set[str] = set()
    for key in by_section:
        by_section[key] = [p for p in by_section[key] if not (p["guid"] in seen or seen.add(p["guid"]))]

    every = [p for posts in by_section.values() for p in posts]
    cache = enrich(every, load_cache())
    with open(CACHE_FILE, "w", encoding="utf-8") as handle:
        json.dump(cache, handle, indent=1, sort_keys=True)
        handle.write("\n")

    for filename, keys, title, description, link, max_items in FEEDS:
        posts = sorted((p for k in keys for p in by_section[k]), key=sort_key, reverse=True)[:max_items]
        with open(filename, "w", encoding="utf-8") as handle:
            handle.write(build_rss(posts, filename, title, description, link))
        with_img = sum(1 for p in posts if p["image"])
        print(f"wrote {filename}: {len(posts)} item(s), {with_img} with images")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
