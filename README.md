# Financial Social-Media Offense Scraper — Phase 1 Demo

> **Demo / Prototype Notice:** This repository is a **Phase 1 proof-of-concept demo** built to run locally at zero cost and grab **50 recent financial social-media offence records** (`output/offenses_50.csv` & `output/offenses_50.json`) so the **intotheopen.ai** team can inspect real regulatory data and validate the concept. It is **not** production infrastructure—for long-term use, this should be rebuilt on the **Phase 2 architecture** outlined below (scheduled cloud workers + IP isolation, broader official/licensed regulator feeds, structured LLM extraction, social-account/post resolution waterfall, PostgreSQL + `pgvector` queueing, and compliance/GDPR review).

Local, zero-cost Python prototype tailored to **intotheopen.ai** (financial-promotion compliance for fintech & financial services marketing). It collects **50 recent records focused on social-media post & ad offences** (**40 UK ASA social-media financial rulings** + **10 US SEC releases prioritized for social-media/messaging mentions**), extracts company and brand names deterministically, captures verbatim quoted ad/post copy, and writes clean JSON and CSV outputs.

## Quick Start

Install dependencies (Python 3.9+):

```bash
python3 -m pip install -r requirements.txt
```

Run the full 50-record social-media-focused MVP:

```bash
python3 run_mvp.py
```

Outputs are written to:
- `output/offenses_50.json`
- `output/offenses_50.csv`

Optional standalone commands:

```bash
python3 scrape_asa.py --limit 40 --delay 1.5 --output output/asa_social.json
python3 scrape_sec.py --limit 10 --scan-pool 25 --delay 1.5 --output output/sec_social.json
python3 run_mvp.py --asa-limit 40 --sec-limit 10 --sec-scan-pool 25 --delay 1.5 --output-dir output
```

## How Social-Media Filtering & Company Extraction Work

1. **UK ASA Financial Social-Media Rulings (`scrape_asa.py`)**
   - Combines ASA's **Financial products and services** topic (`EF4F5DCC-0530-4D6C-94DA8FA47FB1D616`) with all 3 native social-media `media_type` filters:
     - `Social media (paid ad)`
     - `Social media (influencer or affiliate ad)`
     - `Social media (own site)`
   - Uses a rolling 4-year UK `DD/MM/YYYY` date window (ISO `YYYY-MM-DD` returns HTTP 500 on ASA) and paginates via `/page-types/ruling_page/_filteredRuling/?...&page=N`.
   - Also inspects the top 6 newer unfiltered Finance rulings to catch mis-tagged recent paid Facebook/Meta ads (such as Chart Prime Trading LLC and Finelo Ltd).
   - Deterministically extracts `company_name` (legal entity before `t/a`), `brand_name` (trading name after `t/a` or parsed from `Ad description`), `decision` (`Upheld`, etc.), `cap_codes`, `is_paid_ad`, verbatim `offending_post_copy` (`Ad description` section), and `violation_summary` (`Issue` section).

2. **US SEC Litigation Releases (`scrape_sec.py`)**
   - Scans the 25 latest releases from SEC's live RSS feed (`https://www.sec.gov/enforcement-litigation/litigation-releases/rss`, with HTML index fallback) using `User-Agent: IntotheOpenResearch research@intotheopen.ai`.
   - Prioritizes releases mentioning social platforms or messaging apps (`facebook`, `instagram`, `tiktok`, `meta`, `x`, `twitter`, `linkedin`, `youtube`, `whatsapp`, `telegram`, `reddit`, `snapchat`, `"social media"`).
   - Extracts `company_name` and `related_entities` deterministically via corporate-suffix patterns (`LLC`, `Inc.`, `Ltd.`, `Corp.`, `L.P.`, `PLC`, `Co., Ltd.`, etc.) from release titles first, then the opening release body when titles only name individuals.
   - Records `company_source` (`asa_heading`, `sec_title`, `sec_body`, or blank) so downstream reviewers know extraction provenance.

## Unified Output Schema

| Field | Description | CSV Format |
|---|---|---|
| `source` | `asa_ruling` or `sec_litigation` | string |
| `case_id` | e.g., `A26-1345625` or `LR-26725` | string |
| `company_name` | Legal company/entity name when cleanly parseable | string |
| `brand_name` | Trading/brand name (e.g., `Brittania Bullion`, `ChartPrime`) | string |
| `company_source` | Provenance (`asa_heading`, `sec_title`, `sec_body`, or `""`) | string |
| `related_entities` | All corporate entities extracted from heading/title/body | `; `-separated |
| `title` | Ruling or release heading | string |
| `date` | ISO `YYYY-MM-DD` date | string |
| `decision` | ASA outcome (`Upheld`, `Not upheld`, etc.) | string |
| `is_paid_ad` | `True` if ruling/release indicates paid/sponsored promotion | boolean |
| `social_platforms` | Matched platforms (`instagram`, `tiktok`, `x`, `twitter`, `facebook`, `meta`, `linkedin`, `youtube`, `snapchat`, `whatsapp`, `telegram`, `reddit`) | `, `-separated |
| `social_handles` | Non-email `@handle` mentions | `, `-separated |
| `cap_codes` | ASA CAP/BCAP Code rules cited (e.g., `3.1`, `3.7`) | `, `-separated |
| `offending_post_copy` | Verbatim ASA `Ad description` or SEC social-media excerpt sentences | string |
| `violation_summary` | ASA `Issue` section summarizing the compliance breach | string |
| `url` | Canonical source URL (used for deduplication) | string |
| `raw_text` | Full paragraph-normalized text | string |

---

## Phase 2 Roadmap (Handoff — Not Built Yet)

Once the team reviews the Phase 1 dataset, Phase 2 upgrades this prototype into an automated pipeline:

1. **IP Isolation & Scheduling:** Route regulator traffic through proxies (e.g., Webshare free/paid `socks5h://`) or run on a scheduled GitHub Action / cloud worker instead of local machines.
2. **Additional Financial Sources:** Add OpenSanctions (`gb_fca_notices`), UK FCA warning list/notices, and US FINRA Disciplinary Actions (using official APIs/licensed feeds for commercial use).
3. **Structured LLM Extraction:** Pass `raw_text` (and PDF text via `PyMuPDF`) through a low-cost LLM with strict JSON schema output (e.g., Gemini Flash / Flash-Lite) to fill remaining company names, `company_domain`, `offense_category`, `violation_summary`, `social_platform`, `account_handle`, `quoted_post_copy`, `post_date_approx`, `offending_url`, and `is_paid_ad`.
4. **Social Account & Post Resolution Waterfall:**
   - Find missing handles/domains via Serper API, Companies House lookup (UK), + website footer scraping.
   - Pull live posts using managed scrapers (**Apify** actors) to avoid DIY anti-bot maintenance.
   - Query **Meta Ad Library API** (for UK/EU paid ads) and **Wayback Machine CDX API** for deleted posts.
   - Fall back to verbatim `quoted_post_copy` and embedded ruling PDF screenshots when posts have been wiped.
5. **Storage & Queueing:** Move from flat JSON/CSV to **PostgreSQL + `pgvector`** (e.g., Supabase) with a status-based worker queue (`ingested` -> `extracted` -> `account_resolved` -> `post_fetched`).
6. **Compliance / Legal Check:** Review FCA/FINRA terms of service and UK/EU GDPR rules on personal names before commercializing raw scraped data.
