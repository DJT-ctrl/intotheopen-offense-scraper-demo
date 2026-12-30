"""Run the Phase 1 MVP Social-Media Financial Offense Scraper (ASA + FCA + SEC)."""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
from pathlib import Path
from typing import Any

from scrape_asa import extract_social_mentions, scrape_asa
from scrape_fca import scrape_fca
from scrape_sec import scrape_sec

FIELDNAMES = (
    "source",
    "case_id",
    "company_name",
    "brand_name",
    "company_source",
    "related_entities",
    "title",
    "date",
    "decision",
    "is_paid_ad",
    "social_platforms",
    "social_handles",
    "cap_codes",
    "offending_post_copy",
    "violation_summary",
    "url",
    "raw_text",
)


def _normalize_dedupe_key(url: str) -> str:
    return url.strip().rstrip("/")


def normalize_record(record: dict[str, Any]) -> dict[str, Any]:
    """Ensure every merged record matches the unified social-offence schema."""
    raw_text = record.get("raw_text", "") or ""
    platforms = record.get("social_platforms")
    handles = record.get("social_handles")
    if platforms is None or handles is None:
        platforms, handles = extract_social_mentions(raw_text)

    return {
        "source": record.get("source", ""),
        "case_id": record.get("case_id", ""),
        "company_name": record.get("company_name", ""),
        "brand_name": record.get("brand_name", ""),
        "company_source": record.get("company_source", ""),
        "related_entities": list(record.get("related_entities", [])),
        "title": record.get("title", ""),
        "date": record.get("date", ""),
        "decision": record.get("decision", ""),
        "is_paid_ad": bool(record.get("is_paid_ad", False)),
        "social_platforms": list(platforms),
        "social_handles": list(handles),
        "cap_codes": list(record.get("cap_codes", [])),
        "offending_post_copy": record.get("offending_post_copy", ""),
        "violation_summary": record.get("violation_summary", ""),
        "url": record.get("url", "").strip(),
        "raw_text": raw_text,
    }


def merge_and_dedupe(records: list[dict[str, Any]], cap: int) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate records by normalized URL and enforce the total record cap."""
    merged: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    duplicates = 0

    for record in records:
        key = _normalize_dedupe_key(record.get("url", ""))
        if not key or key in seen_urls:
            if key:
                duplicates += 1
            continue
        seen_urls.add(key)
        merged.append(normalize_record(record))
        if len(merged) >= cap:
            break

    return merged, duplicates


def write_outputs(records: list[dict[str, Any]], output_dir: Path) -> tuple[Path, Path]:
    """Write combined records to output/offenses_50.json and output/offenses_50.csv."""
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "offenses_50.json"
    csv_path = output_dir / "offenses_50.csv"

    json_path.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES)
        writer.writeheader()
        for record in records:
            row = dict(record)
            row["related_entities"] = "; ".join(record["related_entities"])
            row["social_platforms"] = ", ".join(record["social_platforms"])
            row["social_handles"] = ", ".join(record["social_handles"])
            row["cap_codes"] = ", ".join(record["cap_codes"])
            writer.writerow(row)

    return json_path, csv_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ASA + FCA + SEC Phase 1 MVP scraper.")
    parser.add_argument("--asa-limit", type=int, default=30, help="Max ASA social-media Finance rulings (default: 30).")
    parser.add_argument("--fca-limit", type=int, default=10, help="Max FCA warning notices via OpenSanctions (default: 10).")
    parser.add_argument("--sec-limit", type=int, default=10, help="Max SEC releases prioritizing social mentions (default: 10).")
    parser.add_argument("--sec-scan-pool", type=int, default=25, help="Recent SEC releases to scan for social mentions (default: 25).")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between HTTP requests in seconds.")
    parser.add_argument(
        "--proxy",
        type=str,
        default=os.environ.get("PROXY_URL") or None,
        help="Optional proxy URL (HTTP/HTTPS/SOCKS5), defaults to $PROXY_URL.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Directory for JSON/CSV outputs (default: output).",
    )
    args = parser.parse_args()

    if args.proxy:
        print("[MVP] Proxy routing enabled.")
    else:
        print("[MVP] No proxy configured (running direct with polite rate limiting). Set --proxy or PROXY_URL to route via a proxy.")

    started = time.monotonic()
    asa_records = scrape_asa(limit=args.asa_limit, delay=args.delay, social_only=True, proxy_url=args.proxy)
    fca_records = scrape_fca(limit=args.fca_limit, proxy_url=args.proxy)
    sec_records = scrape_sec(
        limit=args.sec_limit,
        scan_pool=args.sec_scan_pool,
        delay=args.delay,
        proxy_url=args.proxy,
    )

    cap = args.asa_limit + args.fca_limit + args.sec_limit
    merged, duplicates = merge_and_dedupe(asa_records + fca_records + sec_records, cap=cap)
    json_path, csv_path = write_outputs(merged, args.output_dir)

    elapsed = time.monotonic() - started
    with_company = sum(1 for r in merged if r["company_name"])
    with_brand = sum(1 for r in merged if r["brand_name"])
    with_platform = sum(1 for r in merged if r["social_platforms"])
    with_copy = sum(1 for r in merged if r["offending_post_copy"])
    with_handle = sum(1 for r in merged if r["social_handles"])
    asa_final = sum(1 for r in merged if r["source"] == "asa_ruling")
    fca_final = sum(1 for r in merged if r["source"] == "fca_warning")
    sec_final = sum(1 for r in merged if r["source"] == "sec_litigation")

    print("\n=== Phase 1 Social-Media Offense MVP Summary ===")
    print(f"ASA social records:     {asa_final}")
    print(f"FCA warning records:    {fca_final}")
    print(f"SEC records:            {sec_final}")
    print(f"Duplicates dropped:     {duplicates}")
    print(f"Total records saved:    {len(merged)}")
    print(f"With company_name:      {with_company}/{len(merged)}")
    print(f"With brand_name:        {with_brand}/{len(merged)}")
    print(f"With social platforms:  {with_platform}/{len(merged)}")
    print(f"With post copy/excerpt: {with_copy}/{len(merged)}")
    print(f"With @handles:          {with_handle}/{len(merged)}")
    print(f"JSON output:            {json_path}")
    print(f"CSV output:             {csv_path}")
    print(f"Elapsed time:           {elapsed:.1f}s")


if __name__ == "__main__":
    main()
