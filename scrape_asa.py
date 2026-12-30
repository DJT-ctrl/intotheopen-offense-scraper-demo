"""Fetch recent UK ASA social-media financial rulings with company, brand, and post-copy extraction."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Tag

ASA_BASE_URL = "https://www.asa.org.uk"
ASA_RULINGS_URL = f"{ASA_BASE_URL}/codes-and-rulings/rulings.html"
ASA_FILTERED_URL = f"{ASA_BASE_URL}/page-types/ruling_page/_filteredRuling/"
FINANCE_TOPIC_UUID = "EF4F5DCC-0530-4D6C-94DA8FA47FB1D616"
SOCIAL_MEDIA_TYPE_UUIDS: tuple[str, ...] = (
    "236E89A6-29C7-4131-A89565A9A002969C",  # Social media (paid ad)
    "BE82B1A9-4472-4246-A4C4EAED9D4C8292",  # Social media (influencer or affiliate ad)
    "6A4A30AE-4B48-47CD-B5C0CDB58225A5FD",  # Social media (own site)
)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; IntotheOpenResearch/0.1; +mailto:research@intotheopen.ai)",
    "Accept": "text/html, application/xhtml+xml;q=0.9, */*;q=0.8",
}
REQUEST_DELAY_SECONDS = 1.5
DEFAULT_LOOKBACK_DAYS = 1460

RULING_PATH_RE = re.compile(r"^/rulings/[^/]+\.html$")
CASE_ID_RE = re.compile(r"([ag]\d{2}-\d+)", re.IGNORECASE)
FULL_DATE_RE = re.compile(
    r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})\b"
)
DECISION_RE = re.compile(
    r"^(Upheld in part|Upheld|Not upheld|Informally resolved|No further action)\b",
    re.IGNORECASE,
)
PAID_AD_RE = re.compile(r"\b(paid[- ]for|sponsored|promoted post|boosted post|meta ad)\b", re.IGNORECASE)
AD_BRAND_RE = re.compile(
    r"\b(?:ad|ads|post|posts|reel|video|listing|listings)\s+for\s+([A-Z][A-Za-z0-9&'.\- ]{1,60}?)(?:,|\s+seen\b|\s+featured\b|\s+included\b|\s+stated\b|\s+showed\b|\s+a\s+|\s+an\s+)"
)
CAP_CODE_RE = re.compile(r"\b(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)\b")
HANDLE_RE = re.compile(r"(?<![\w.])@([A-Za-z0-9_](?:[A-Za-z0-9._]{0,28}[A-Za-z0-9_])?)")
SOCIAL_PLATFORM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("instagram", re.compile(r"\binstagram\b", re.IGNORECASE)),
    ("tiktok", re.compile(r"\btik\s?tok\b", re.IGNORECASE)),
    ("x", re.compile(r"(?i:\bx\.com\b)|\bX\s*\(formerly\s+Twitter\)|\b(?:on|via|from)\s+X\b")),
    ("twitter", re.compile(r"\btwitter\b", re.IGNORECASE)),
    ("facebook", re.compile(r"\bfacebook\b", re.IGNORECASE)),
    (
        "meta",
        re.compile(r"\bmeta\s+(?:ad|ads|advertising|platform|platforms|business|library|sponsored)\b|\b(?:on|via)\s+Meta\b", re.IGNORECASE),
    ),
    ("linkedin", re.compile(r"\blinkedin\b", re.IGNORECASE)),
    ("youtube", re.compile(r"\byoutube\b", re.IGNORECASE)),
    ("snapchat", re.compile(r"\bsnapchat\b", re.IGNORECASE)),
    ("whatsapp", re.compile(r"\bwhatsapp\b", re.IGNORECASE)),
    ("telegram", re.compile(r"\btelegram\b", re.IGNORECASE)),
    ("reddit", re.compile(r"\breddit\b", re.IGNORECASE)),
)


def normalize_url(url: str) -> str:
    """Resolve relative ASA links and strip whitespace."""
    return urljoin(ASA_BASE_URL, url.strip())


def parse_asa_date(raw_date: str | None) -> str:
    """Normalize ASA dates like '14 October 2026' to ISO YYYY-MM-DD."""
    if not raw_date:
        return ""
    match = FULL_DATE_RE.search(" ".join(raw_date.split()))
    if not match:
        return ""
    try:
        return datetime.strptime(match.group(1), "%d %B %Y").date().isoformat()
    except ValueError:
        return ""


def extract_social_mentions(text: str) -> tuple[list[str], list[str]]:
    """Detect social platform mentions and non-email @handles in ruling text."""
    platforms = [name for name, pattern in SOCIAL_PLATFORM_PATTERNS if pattern.search(text)]
    handles: list[str] = []
    seen_lower: set[str] = set()
    for match in HANDLE_RE.finditer(text):
        handle = f"@{match.group(1)}"
        key = handle.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            handles.append(handle)
    return sorted(platforms), sorted(handles, key=str.lower)


def parse_company_and_brand(title: str, ad_description: str = "") -> tuple[str, str, str]:
    """Split legal company name and trading/brand name from ASA heading & ad copy."""
    cleaned = re.sub(r"^ASA Ruling on\s+", "", title.strip(), flags=re.IGNORECASE).strip()
    company_name = cleaned
    brand_name = ""

    ta_match = re.split(r"\s+t/a\s+", cleaned, maxsplit=1, flags=re.IGNORECASE)
    if len(ta_match) == 2:
        company_name = ta_match[0].strip()
        brand_name = ta_match[1].strip()
    elif ad_description:
        ad_match = AD_BRAND_RE.search(ad_description)
        if ad_match:
            candidate = ad_match.group(1).strip()
            if candidate.lower() != company_name.lower():
                brand_name = candidate

    company_source = "asa_heading" if company_name else ""
    return company_name, brand_name, company_source


def _fetch_with_retry(
    client: httpx.Client,
    url: str,
    params: list[tuple[str, str]] | dict[str, str] | None = None,
    timeout: float = 25.0,
) -> httpx.Response:
    """GET a URL with a single backoff retry on transient 429/5xx errors."""
    for attempt in range(2):
        response = client.get(url, params=params, headers=HEADERS, follow_redirects=True, timeout=timeout)
        if response.status_code in (429, 500, 502, 503, 504) and attempt == 0:
            time.sleep(3.0)
            continue
        response.raise_for_status()
        return response
    return response  # pragma: no cover


def _extract_ruling_links(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    links: list[str] = []
    seen: set[str] = set()
    for anchor in soup.select("a[href*='/rulings/']"):
        href = anchor.get("href", "")
        if not href:
            continue
        full_url = normalize_url(href)
        path = urlparse(full_url).path
        if not RULING_PATH_RE.match(path):
            continue
        if full_url not in seen:
            seen.add(full_url)
            links.append(full_url)
    return links


def resolve_filter_uuids(client: httpx.Client) -> tuple[str, list[str]]:
    """Discover Finance topic and social media_type UUIDs dynamically with fallbacks."""
    topic_uuid = FINANCE_TOPIC_UUID
    media_uuids = list(SOCIAL_MEDIA_TYPE_UUIDS)
    try:
        resp = _fetch_with_retry(client, ASA_RULINGS_URL, params={"date_period": "past_year"})
        soup = BeautifulSoup(resp.text, "html.parser")
        form = soup.find("form", id="form-filter")
        if form is not None:
            for inp in form.find_all("input", attrs={"name": "topic"}):
                parent = inp.find_parent(["li", "div", "label"])
                label = parent.get_text(" ", strip=True).lower() if parent else ""
                if "financial products" in label and inp.get("value"):
                    topic_uuid = str(inp["value"])
                    break
            found_media: list[str] = []
            for inp in form.find_all("input", attrs={"name": "media_type"}):
                parent = inp.find_parent(["li", "div", "label"])
                label = parent.get_text(" ", strip=True).lower() if parent else ""
                if "social media" in label and inp.get("value"):
                    found_media.append(str(inp["value"]))
            if found_media:
                media_uuids = found_media
    except httpx.HTTPError as exc:
        print(f"[ASA] Filter lookup failed ({exc}); using cached Finance/social UUIDs.")
    return topic_uuid, media_uuids


def fetch_listing_urls(
    client: httpx.Client,
    limit: int = 40,
    delay: float = REQUEST_DELAY_SECONDS,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    max_pages: int = 5,
    social_only: bool = True,
) -> tuple[list[str], list[str]]:
    """Collect social-media Finance ruling URLs plus recent unfiltered Finance URLs for mis-tagged ads."""
    topic_uuid, media_uuids = resolve_filter_uuids(client)
    end_dt = date.today()
    start_dt = end_dt - timedelta(days=lookback_days)

    # ASA requires UK DD/MM/YYYY format; ISO YYYY-MM-DD returns HTTP 500.
    base_params: list[tuple[str, str]] = [
        ("topic", topic_uuid),
        ("custom_date", "1"),
        ("from_date", start_dt.strftime("%d/%m/%Y")),
        ("to_date", end_dt.strftime("%d/%m/%Y")),
    ]
    filter_params = list(base_params)
    if social_only:
        for media_uuid in media_uuids:
            filter_params.append(("media_type", media_uuid))

    social_urls: list[str] = []
    seen: set[str] = set()

    if delay > 0:
        time.sleep(delay)
    page1_resp = _fetch_with_retry(client, ASA_RULINGS_URL, params=filter_params)
    for url in _extract_ruling_links(page1_resp.text):
        if url not in seen:
            seen.add(url)
            social_urls.append(url)
        if len(social_urls) >= limit:
            break

    page = 2
    while len(social_urls) < limit and page <= max_pages:
        if delay > 0:
            time.sleep(delay)
        resp = _fetch_with_retry(client, ASA_FILTERED_URL, params=filter_params + [("page", str(page))])
        if not resp.text.strip():
            break
        added = 0
        for url in _extract_ruling_links(resp.text):
            if url not in seen:
                seen.add(url)
                social_urls.append(url)
                added += 1
            if len(social_urls) >= limit:
                break
        if added == 0:
            break
        page += 1

    # Catch newer mis-tagged Finance rulings (e.g. Facebook ads not carrying a social media_type tag).
    supplemental_urls: list[str] = []
    if social_only:
        if delay > 0:
            time.sleep(delay)
        unfiltered_resp = _fetch_with_retry(client, ASA_RULINGS_URL, params=base_params)
        for url in _extract_ruling_links(unfiltered_resp.text)[:6]:
            if url not in seen:
                supplemental_urls.append(url)

    return social_urls, supplemental_urls


def _clean_text(node: Any) -> str:
    for tag in node.select("script, style, noscript"):
        tag.decompose()
    raw = node.get_text("\n")
    return "\n\n".join(line for line in (" ".join(l.split()) for l in raw.splitlines()) if line)


def _extract_sections(body_node: Tag) -> dict[str, str]:
    """Split ASA ruling body by its <h2> section headings."""
    sections: dict[str, list[str]] = {}
    current_key = ""
    for child in body_node.children:
        if isinstance(child, Tag) and child.name == "h2":
            current_key = " ".join(child.get_text(" ", strip=True).split()).lower()
            sections.setdefault(current_key, [])
            continue
        if current_key and isinstance(child, Tag):
            txt = " ".join(child.get_text(" ", strip=True).split())
            if txt:
                sections[current_key].append(txt)
    return {key: "\n\n".join(parts) for key, parts in sections.items()}


def extract_ruling_data(html: str, url: str) -> dict[str, Any]:
    """Parse structured social-offence fields from an ASA ruling detail page."""
    soup = BeautifulSoup(html, "html.parser")

    heading = soup.select_one("h1.heading") or soup.find("h1")
    title = " ".join(heading.get_text(" ", strip=True).split()) if heading else ""
    if not title and soup.title:
        title = soup.title.get_text(" ", strip=True).split(" - ASA")[0].strip()

    case_match = CASE_ID_RE.search(urlparse(url).path)
    case_id = case_match.group(1).upper() if case_match else ""

    decision = ""
    iso_date = ""
    for meta_span in soup.select("li.meta-listing-item span.caption"):
        meta_text = " ".join(meta_span.get_text(" ", strip=True).split())
        if not decision:
            dec_match = DECISION_RE.match(meta_text)
            if dec_match:
                decision = dec_match.group(1)
        if not iso_date:
            parsed = parse_asa_date(meta_text)
            if parsed:
                iso_date = parsed
        if decision and iso_date:
            break
    if not iso_date:
        iso_date = parse_asa_date(soup.get_text(" ", strip=True))

    body_node = soup.select_one("div.main-content") or soup.select_one("main") or soup.body or soup
    sections = _extract_sections(body_node)
    raw_text = _clean_text(body_node)

    offending_post_copy = sections.get("ad description", "")
    violation_summary = sections.get("issue", "")
    cap_section = next((val for key, val in sections.items() if "cap code" in key), "")
    cap_codes = sorted(set(CAP_CODE_RE.findall(cap_section)), key=lambda c: [int(p) for p in c.split(".")])

    company_name, brand_name, company_source = parse_company_and_brand(title, offending_post_copy)
    social_platforms, social_handles = extract_social_mentions(raw_text)
    is_paid_ad = bool(PAID_AD_RE.search(offending_post_copy or raw_text))

    return {
        "source": "asa_ruling",
        "case_id": case_id,
        "title": title,
        "company_name": company_name,
        "brand_name": brand_name,
        "company_source": company_source,
        "related_entities": [company_name] if company_name else [],
        "date": iso_date,
        "url": url,
        "decision": decision,
        "is_paid_ad": is_paid_ad,
        "social_platforms": social_platforms,
        "social_handles": social_handles,
        "cap_codes": cap_codes,
        "offending_post_copy": offending_post_copy,
        "violation_summary": violation_summary,
        "raw_text": raw_text,
    }


def scrape_asa(
    limit: int = 40,
    delay: float = REQUEST_DELAY_SECONDS,
    social_only: bool = True,
    proxy_url: str | None = None,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Scrape recent UK ASA social-media Financial products & services rulings."""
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

    records: list[dict[str, Any]] = []
    try:
        social_urls, supplemental_urls = fetch_listing_urls(
            client, limit=limit, delay=delay, social_only=social_only
        )
        print(
            f"[ASA] Found {len(social_urls)} tagged social-media Finance rulings"
            + (f" (+{len(supplemental_urls)} newer Finance pages to check for mis-tagged social ads)" if supplemental_urls else "")
        )

        # Check newer unfiltered rulings first so mis-tagged recent Facebook/Meta ads are captured.
        for idx, url in enumerate(supplemental_urls, start=1):
            if delay > 0:
                time.sleep(delay)
            slug = url.rsplit("/", 1)[-1]
            try:
                resp = _fetch_with_retry(client, url)
                record = extract_ruling_data(resp.text, url)
                if record["social_platforms"]:
                    records.append(record)
                    print(
                        f"[ASA extra {idx}/{len(supplemental_urls)}] KEPT {record['case_id'] or slug} "
                        f"({record['date']}) {record['company_name']!r} | social: {','.join(record['social_platforms'])}"
                    )
                else:
                    print(f"[ASA extra {idx}/{len(supplemental_urls)}] skip non-social {record['case_id'] or slug}")
            except httpx.HTTPError as exc:
                print(f"[ASA extra {idx}/{len(supplemental_urls)}] {slug}: HTTP error ({exc}), skipping")

        for idx, url in enumerate(social_urls, start=1):
            if delay > 0:
                time.sleep(delay)
            slug = url.rsplit("/", 1)[-1]
            try:
                resp = _fetch_with_retry(client, url)
                record = extract_ruling_data(resp.text, url)
                if not record["raw_text"]:
                    print(f"[ASA {idx}/{len(social_urls)}] {slug}: empty body, skipping")
                    continue
                records.append(record)
                platforms_str = ",".join(record["social_platforms"]) or "-"
                brand_str = f" (brand: {record['brand_name']})" if record["brand_name"] else ""
                print(
                    f"[ASA {idx}/{len(social_urls)}] {record['case_id'] or slug} ({record['date']}) "
                    f"{record['company_name']}{brand_str} | social: {platforms_str}"
                )
            except httpx.HTTPError as exc:
                print(f"[ASA {idx}/{len(social_urls)}] {slug}: HTTP error ({exc}), skipping")
    finally:
        if owns_client:
            client.close()

    # Sort newest first and enforce the requested limit.
    records.sort(key=lambda r: r.get("date", ""), reverse=True)
    return records[:limit]


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape recent UK ASA social-media Finance rulings.")
    parser.add_argument("--limit", type=int, default=40, help="Max rulings to fetch (default: 40).")
    parser.add_argument(
        "--delay",
        type=float,
        default=REQUEST_DELAY_SECONDS,
        help=f"Seconds between requests (default: {REQUEST_DELAY_SECONDS}).",
    )
    parser.add_argument(
        "--all-media",
        action="store_true",
        help="Disable social-media media_type filtering and fetch all Finance rulings.",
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
        default=Path("output/asa_social.json"),
        help="Output JSON path (default: output/asa_social.json).",
    )
    args = parser.parse_args()

    records = scrape_asa(
        limit=args.limit,
        delay=args.delay,
        social_only=not args.all_media,
        proxy_url=args.proxy,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[ASA] Saved {len(records)} records to {args.output}")


if __name__ == "__main__":
    main()
