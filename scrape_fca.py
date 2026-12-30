"""Fetch recent UK FCA warning notices via the open OpenSanctions gb_fca_notices feed.

Direct requests to fca.org.uk return HTTP 403 bot protection, so Phase 1 uses the
official, open OpenSanctions FollowTheMoney bulk feed (entities.ftm.json), which
links each FCA LegalEntity (name, website, phones, emails, FCA notice URL) to its
Sanction record (authority, listingDate).
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from scrape_asa import extract_social_mentions

FCA_OPENSANCTIONS_FTM_URL = "https://data.opensanctions.org/datasets/latest/gb_fca_notices/entities.ftm.json"
HEADERS = {
    "User-Agent": "IntotheOpenResearch/0.1 (+mailto:research@intotheopen.ai)",
    "Accept": "application/json, text/plain;q=0.9, */*;q=0.8",
}
SOCIAL_DOMAIN_RE = re.compile(
    r"(facebook|fb\.com|instagram|tiktok|twitter|x\.com|linkedin|youtube|youtu\.be|t\.me|telegram|whatsapp|snapchat|reddit)",
    re.IGNORECASE,
)


def make_client(proxy_url: str | None = None, timeout: float = 45.0) -> httpx.Client:
    """Create an httpx.Client configured with an optional HTTP/HTTPS/SOCKS5 proxy."""
    kwargs: dict[str, Any] = {
        "headers": HEADERS,
        "follow_redirects": True,
        "timeout": timeout,
    }
    if proxy_url:
        kwargs["proxy"] = proxy_url
    return httpx.Client(**kwargs)


def parse_entity_company_and_brand(names: list[str]) -> tuple[str, str]:
    """Split FCA entity display name into legal company_name and optional t/a brand_name."""
    if not names:
        return "", ""
    primary = " ".join(names[0].split()).strip()
    parts = re.split(r"\s+t/a\s+", primary, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return primary, ""


def _build_fca_record(entity_id: str, entity_props: dict[str, list[str]], listing_date: str) -> dict[str, Any]:
    names = entity_props.get("name", [])
    company_name, brand_name = parse_entity_company_and_brand(names)
    source_urls = [u for u in entity_props.get("sourceUrl", []) if u.startswith("http")]
    fca_url = next((u for u in source_urls if "fca.org.uk/news/warnings/" in u), "") or (source_urls[0] if source_urls else f"https://www.opensanctions.org/entities/{entity_id}/")
    websites = entity_props.get("website", [])
    phones = entity_props.get("phone", [])
    emails = entity_props.get("email", [])
    addresses = entity_props.get("address", [])

    # Summarize structured notice metadata into clean searchable raw_text.
    lines = [
        f"UK Financial Conduct Authority (FCA) Warning Notice: {names[0] if names else entity_id}",
        f"Listing date: {listing_date}" if listing_date else "",
        f"Aliases: {', '.join(names[1:])}" if len(names) > 1 else "",
        f"Websites: {', '.join(websites)}" if websites else "",
        f"Emails: {', '.join(emails)}" if emails else "",
        f"Phones: {', '.join(phones)}" if phones else "",
        f"Addresses: {'; '.join(addresses)}" if addresses else "",
        f"Source URL: {fca_url}",
    ]
    raw_text = "\n\n".join(line for line in lines if line)
    combined_for_social = " ".join([raw_text, " ".join(websites), " ".join(names)])
    social_platforms, social_handles = extract_social_mentions(combined_for_social)

    if any(SOCIAL_DOMAIN_RE.search(w) for w in websites):
        offending_copy = f"Associated websites/links: {', '.join(websites)}"
    else:
        offending_copy = f"Websites: {', '.join(websites)}" if websites else ""

    return {
        "source": "fca_warning",
        "case_id": entity_id,
        "title": f"FCA Warning: {names[0] if names else entity_id}",
        "company_name": company_name,
        "brand_name": brand_name,
        "company_source": "fca_opensanctions" if company_name else "",
        "related_entities": list(dict.fromkeys(names)),
        "date": listing_date,
        "url": fca_url,
        "decision": "Warning",
        "is_paid_ad": False,
        "social_platforms": social_platforms,
        "social_handles": social_handles,
        "cap_codes": [],
        "offending_post_copy": offending_copy,
        "violation_summary": "Unauthorised firm or clone firm warning issued by the UK Financial Conduct Authority (FCA).",
        "raw_text": raw_text,
    }


def scrape_fca(
    limit: int = 10,
    proxy_url: str | None = None,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Stream OpenSanctions gb_fca_notices and return the `limit` most recent FCA warnings."""
    owns_client = client is None
    if client is None:
        client = make_client(proxy_url=proxy_url)

    entities: dict[str, dict[str, list[str]]] = {}
    latest_dates: dict[str, str] = {}
    try:
        print("[FCA] Streaming OpenSanctions gb_fca_notices (entities.ftm.json)...")
        with client.stream("GET", FCA_OPENSANCTIONS_FTM_URL) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                obj = json.loads(line)
                schema = obj.get("schema")
                props = obj.get("properties") or {}
                if schema == "LegalEntity" or schema == "Company":
                    ent_id = obj.get("id", "")
                    if ent_id:
                        entities[ent_id] = props
                elif schema == "Sanction":
                    dates = sorted(d for d in props.get("listingDate", []) if d)
                    if not dates:
                        continue
                    best_date = dates[-1]
                    for ent_id in props.get("entity", []):
                        if best_date > latest_dates.get(ent_id, ""):
                            latest_dates[ent_id] = best_date
    finally:
        if owns_client:
            client.close()

    # Keep only entities that exist in our map, sorted by most recent listingDate.
    ranked = sorted(
        ((ent_id, dt) for ent_id, dt in latest_dates.items() if ent_id in entities),
        key=lambda item: (item[1], item[0]),
        reverse=True,
    )
    records = [_build_fca_record(ent_id, entities[ent_id], dt) for ent_id, dt in ranked[:limit]]
    for idx, rec in enumerate(records, start=1):
        plat = ",".join(rec["social_platforms"]) or "-"
        print(f"[FCA {idx}/{len(records)}] {rec['date']} {rec['company_name']} | social: {plat}")
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch recent UK FCA warning notices via OpenSanctions.")
    parser.add_argument("--limit", type=int, default=10, help="Max FCA warnings to return (default: 10).")
    parser.add_argument(
        "--proxy",
        type=str,
        default=os.environ.get("PROXY_URL") or None,
        help="Optional proxy URL (HTTP/HTTPS/SOCKS5), defaults to $PROXY_URL.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("output/fca_warnings.json"),
        help="Output JSON path (default: output/fca_warnings.json).",
    )
    args = parser.parse_args()

    records = scrape_fca(limit=args.limit, proxy_url=args.proxy)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[FCA] Saved {len(records)} records to {args.output}")


if __name__ == "__main__":
    main()
