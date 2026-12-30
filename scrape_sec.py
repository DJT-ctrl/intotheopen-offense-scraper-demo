"""Fetch recent US SEC Litigation Releases with company-entity and social-mention extraction."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from scrape_asa import extract_social_mentions

SEC_BASE_URL = "https://www.sec.gov"
SEC_RSS_URL = "https://www.sec.gov/enforcement-litigation/litigation-releases/rss"
SEC_INDEX_URL = "https://www.sec.gov/enforcement-litigation/litigation-releases"
HEADERS = {
    "User-Agent": "IntotheOpenResearch research@intotheopen.ai",
    "Accept": "application/rss+xml, application/xml, text/html;q=0.9, */*;q=0.8",
}
REQUEST_DELAY_SECONDS = 1.5
DC_NS = "{http://purl.org/dc/elements/1.1/}"
CASE_ID_RE = re.compile(r"\bLR[- ]?(\d+)\b", re.IGNORECASE)
INDEX_DATE_FORMATS = ("%b. %d, %Y", "%b %d, %Y", "%B %d, %Y", "%Y-%m-%d")

# Match legal entity names ending in common corporate suffixes.
ENTITY_SUFFIX_RE = re.compile(
    r"(?<!\w)"
    r"([A-Z][A-Za-z0-9&'.\-]*(?:\s+(?:[A-Z0-9][A-Za-z0-9&'.\-]*|of|and|the|f/k/a)){0,6}"
    r",?\s+(?:Co\.,\s*Ltd\.?|LLC|L\.L\.C\.|Inc\.?|Ltd\.?|Corp\.?|Corporation|L\.P\.|LP|LLP|PLC|GmbH|AG|S\.A\.|N\.V\.))"
    r"(?!\w)"
)
TITLE_PREFIX_ENTITY_RE = re.compile(r"^([A-Z][A-Za-z0-9&'.\- ]{2,40}):\s+")
ENTITY_STOPLIST = (
    "securities and exchange commission",
    "united states district court",
    "district court",
    "u.s. attorney",
    "department of justice",
)
SOCIAL_SENTENCE_RE = re.compile(
    r"\b(social media|instagram|tiktok|tik tok|facebook|meta ad|twitter|x\.com|linkedin|youtube|whatsapp|telegram|reddit|snapchat|influencer|online ad)\b",
    re.IGNORECASE,
)


def normalize_url(url: str) -> str:
    """Resolve relative SEC links and strip trailing whitespace/slashes."""
    return urljoin(SEC_BASE_URL, url.strip()).rstrip("/")


def parse_sec_date(raw_date: str | None) -> str:
    """Normalize SEC RSS (RFC 2822) or index dates to ISO YYYY-MM-DD."""
    if not raw_date:
        return ""
    text = " ".join(raw_date.split())
    try:
        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    for fmt in INDEX_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def extract_case_id(creator: str | None, url: str) -> str:
    """Extract normalized LR-XXXXX identifier from dc:creator or release URL."""
    for candidate in (creator or "", url):
        match = CASE_ID_RE.search(candidate)
        if match:
            return f"LR-{match.group(1)}"
    return ""


def _clean_entity(raw: str) -> str:
    cleaned = " ".join(raw.replace("\u00a0", " ").split()).strip(" ,;.")
    cleaned = re.sub(
        r"^(?:(?:former|then|alleged)\s+)?(?:(?:CEO|CFO|COO|CTO|CIO|president|founder|co-founder|owner|director|officer|manager|principal|chairman|representative|broker|employee|executive)\s+of\s+)+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"^(?:and|the|against|by|from|in|of|formerly|for|at|with|as|v\.|called|named)\s+", "", cleaned, flags=re.IGNORECASE)
    # Restore trailing period for abbreviated suffixes that read cleaner with one.
    if re.search(r"\b(?:Inc|Ltd|Corp|Co)$", cleaned):
        cleaned += "."
    return cleaned


def _find_entities(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in ENTITY_SUFFIX_RE.finditer(text):
        entity = _clean_entity(match.group(1))
        # Avoid capturing multi-defendant fragments like "John Doe, Foo LLC" from titles.
        lower = entity.lower()
        if any(stop in lower for stop in ENTITY_STOPLIST):
            continue
        if len(entity) < 4 or lower in seen:
            continue
        seen.add(lower)
        found.append(entity)
    return found


def extract_company_entities(title: str, raw_text: str) -> tuple[str, list[str], str]:
    """Extract primary company_name and related corporate entities from SEC title/body."""
    title_entities: list[str] = []
    seen: set[str] = set()

    # Check prefix labels like "CryptoFX: Ismael Zarco Sanchez et al."
    prefix_match = TITLE_PREFIX_ENTITY_RE.match(title.strip())
    if prefix_match:
        prefix = prefix_match.group(1).strip()
        title_entities.append(prefix)
        seen.add(prefix.lower())

    # Split title defendant lists on ';' and ', and ' so individuals don't merge into company names.
    for segment in re.split(r";|\band\b", title):
        segment = segment.strip()
        if not segment:
            continue
        for ent in _find_entities(segment):
            if ent.lower() not in seen:
                seen.add(ent.lower())
                title_entities.append(ent)

    if title_entities:
        # Also pick up any extra entities from the body for related_entities.
        all_entities = list(title_entities)
        for ent in _find_entities(raw_text[:3000]):
            if ent.lower() not in seen:
                seen.add(ent.lower())
                all_entities.append(ent)
        return title_entities[0], all_entities, "sec_title"

    # Fallback: scan release body text when the title only names individuals.
    body_entities = _find_entities(raw_text[:3000])
    if body_entities:
        return body_entities[0], body_entities, "sec_body"

    return "", [], ""


def extract_social_excerpts(raw_text: str, max_chars: int = 1200) -> str:
    """Pull sentences mentioning social media or online ads from an SEC release body."""
    flat = " ".join(raw_text.split())
    sentences = re.split(r"(?<=[.!?])\s+", flat)
    hits = [s.strip() for s in sentences if SOCIAL_SENTENCE_RE.search(s)]
    joined = " ".join(hits)
    return joined[:max_chars].strip()


def _clean_text(node: Any) -> str:
    """Convert an HTML node into clean, paragraph-separated text."""
    for tag in node.select("script, style, noscript"):
        tag.decompose()
    raw = node.get_text("\n")
    lines = [" ".join(line.split()) for line in raw.splitlines()]
    return "\n\n".join(line for line in lines if line)


def extract_release_text(html: str) -> str:
    """Extract clean litigation release body text from an SEC detail page."""
    soup = BeautifulSoup(html, "html.parser")
    for selector in (".field--name-body", "article", "main", "#main-content"):
        node = soup.select_one(selector)
        if node is not None:
            text = _clean_text(node)
            if text:
                return text
    return _clean_text(soup.body or soup)


def _fetch_with_retry(
    client: httpx.Client,
    url: str,
    timeout: float = 25.0,
) -> httpx.Response:
    """GET a URL with a single backoff retry on transient 429/5xx errors."""
    for attempt in range(2):
        response = client.get(url, headers=HEADERS, follow_redirects=True, timeout=timeout)
        if response.status_code in (429, 500, 502, 503, 504) and attempt == 0:
            time.sleep(3.0)
            continue
        response.raise_for_status()
        return response
    return response  # pragma: no cover


def _parse_rss_items(xml_bytes: bytes, limit: int) -> list[dict[str, str]]:
    root = ET.fromstring(xml_bytes)
    items: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        link = (item.findtext("link") or "").strip()
        if not link:
            continue
        url = normalize_url(link)
        title = " ".join((item.findtext("title") or "").split())
        creator = (item.findtext(f"{DC_NS}creator") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        items.append(
            {
                "case_id": extract_case_id(creator, url),
                "title": title,
                "date": parse_sec_date(pub_date),
                "url": url,
            }
        )
        if len(items) >= limit:
            break
    return items


def _parse_index_items(html: str, limit: int) -> list[dict[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in soup.select("table tbody tr"):
        cells = row.find_all("td")
        if len(cells) < 2:
            continue
        date_raw = cells[0].get_text(" ", strip=True)
        link = cells[1].select_one("a[href*='/litigation-releases/lr-']")
        if link is None:
            continue
        url = normalize_url(link.get("href", ""))
        if not url or url in seen:
            continue
        seen.add(url)
        title = link.get_text(" ", strip=True)
        row_text = cells[1].get_text(" ", strip=True)
        items.append(
            {
                "case_id": extract_case_id(row_text, url),
                "title": title,
                "date": parse_sec_date(date_raw),
                "url": url,
            }
        )
        if len(items) >= limit:
            break
    return items


def fetch_feed_items(client: httpx.Client, limit: int = 25) -> list[dict[str, str]]:
    """Fetch recent SEC litigation release metadata from RSS with HTML index fallback."""
    items: list[dict[str, str]] = []
    try:
        rss_resp = _fetch_with_retry(client, SEC_RSS_URL)
        items = _parse_rss_items(rss_resp.content, limit=limit)
    except (httpx.HTTPError, ET.ParseError) as exc:
        print(f"[SEC] RSS fetch failed ({exc}); falling back to HTML index.")

    if len(items) >= limit:
        return items[:limit]

    seen_urls = {item["url"] for item in items}
    index_resp = _fetch_with_retry(client, SEC_INDEX_URL)
    for entry in _parse_index_items(index_resp.text, limit=limit + len(items)):
        if entry["url"] not in seen_urls:
            seen_urls.add(entry["url"])
            items.append(entry)
        if len(items) >= limit:
            break
    return items[:limit]


def _social_priority(record: dict[str, Any]) -> tuple[int, int, str]:
    """Rank SEC releases mentioning social platforms or 'social media' highest."""
    has_platform = 1 if record["social_platforms"] else 0
    has_excerpt = 1 if record["offending_post_copy"] else 0
    return (has_platform, has_excerpt, record["date"])


def scrape_sec(
    limit: int = 10,
    scan_pool: int = 25,
    delay: float = REQUEST_DELAY_SECONDS,
    proxy_url: str | None = None,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Scan recent SEC Litigation Releases and return top `limit` prioritizing social-media offences."""
    owns_client = client is None
    if client is None:
        client_kwargs: dict[str, Any] = {
            "headers": HEADERS,
            "follow_redirects": True,
            "timeout": 25.0,
        }
        if proxy_url:
            client_kwargs["proxy"] = proxy_url
        client = httpx.Client(**client_kwargs)

    candidates: list[dict[str, Any]] = []
    try:
        feed_items = fetch_feed_items(client, limit=max(limit, scan_pool))
        print(f"[SEC] Scanning {len(feed_items)} recent releases (returning top {limit} prioritizing social media)...")

        for idx, item in enumerate(feed_items, start=1):
            if delay > 0:
                time.sleep(delay)
            url = item["url"]
            case_label = item["case_id"] or url.rsplit("/", 1)[-1]
            try:
                resp = _fetch_with_retry(client, url)
                raw_text = extract_release_text(resp.text)
                if not raw_text:
                    print(f"[SEC {idx}/{len(feed_items)}] {case_label}: empty body, skipping")
                    continue
                company_name, related_entities, company_source = extract_company_entities(item["title"], raw_text)
                social_platforms, social_handles = extract_social_mentions(raw_text)
                social_excerpt = extract_social_excerpts(raw_text)

                candidates.append(
                    {
                        "source": "sec_litigation",
                        "case_id": item["case_id"],
                        "title": item["title"],
                        "company_name": company_name,
                        "brand_name": "",
                        "company_source": company_source,
                        "related_entities": related_entities,
                        "date": item["date"],
                        "url": url,
                        "decision": "",
                        "is_paid_ad": bool(re.search(r"\bpaid[- ]for\b|\bsponsored\b|\bpaid promotion\b", raw_text, re.IGNORECASE)),
                        "social_platforms": social_platforms,
                        "social_handles": social_handles,
                        "cap_codes": [],
                        "offending_post_copy": social_excerpt,
                        "violation_summary": "",
                        "raw_text": raw_text,
                    }
                )
                print(
                    f"[SEC {idx}/{len(feed_items)}] {case_label} ({item['date']}) "
                    f"company={company_name or '-'} | social={','.join(social_platforms) or ('excerpt' if social_excerpt else '-')}"
                )
            except httpx.HTTPError as exc:
                print(f"[SEC {idx}/{len(feed_items)}] {case_label}: HTTP error ({exc}), skipping")
    finally:
        if owns_client:
            client.close()

    candidates.sort(key=_social_priority, reverse=True)
    return candidates[:limit]


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape recent US SEC Litigation Releases.")
    parser.add_argument("--limit", type=int, default=10, help="Max releases to return (default: 10).")
    parser.add_argument("--scan-pool", type=int, default=25, help="Recent releases to scan for social mentions (default: 25).")
    parser.add_argument(
        "--delay",
        type=float,
        default=REQUEST_DELAY_SECONDS,
        help=f"Seconds between requests (default: {REQUEST_DELAY_SECONDS}).",
    )
    parser.add_argument(
        "--proxy",
        type=str,
        default=os.environ.get("PROXY_URL") or None,
        help="Optional proxy URL (HTTP/HTTPS/SOCKS5), defaults to $PROXY_URL.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("output/sec_social.json"),
        help="Output JSON path (default: output/sec_social.json).",
    )
    args = parser.parse_args()

    records = scrape_sec(
        limit=args.limit,
        scan_pool=args.scan_pool,
        delay=args.delay,
        proxy_url=args.proxy,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[SEC] Saved {len(records)} records to {args.output}")


if __name__ == "__main__":
    main()
