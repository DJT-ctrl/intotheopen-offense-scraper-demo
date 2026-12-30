# Financial Social-Media Offense Scraper — Phase 1 Demo

> **Demo / Prototype Notice:** This repository is a **Phase 1 proof-of-concept demo** built to run locally at zero cost and grab **50 recent financial offense records** (`output/offenses_50.csv` & `output/offenses_50.json`) so the **intotheopen.ai** team can inspect real regulatory data and validate the concept. It is **not** production infrastructure—for long-term use, this should be rebuilt on the **Phase 2 architecture** outlined below (scheduled cloud workers + IP isolation, official/licensed regulator feeds, structured LLM extraction, social-account/post resolution waterfall, PostgreSQL + `pgvector` queue, and compliance/GDPR review).

Local, zero-cost Python prototype tailored to **intotheopen.ai** (financial-promotion compliance for fintech & financial services marketing). It collects **50 recent records across 3 regulators**:
- **30 UK ASA social-media financial rulings** (with verbatim post copy, brand names, CAP codes & violation summaries)
- **10 UK FCA warning notices** (via the open **OpenSanctions `gb_fca_notices`** feed, since direct `fca.org.uk` scraping returns HTTP 403)
- **10 US SEC litigation releases** (prioritized for social-media/messaging mentions)

## Quick Start

Install dependencies (Python 3.9+):

```bash
python3 -m pip install -r requirements.txt
```

Run the full 50-record demo across ASA + FCA + SEC:

```bash
python3 run_mvp.py
```

Outputs are written to:
- `output/offenses_50.json`
- `output/offenses_50.csv`

Optional standalone commands:

```bash
python3 scrape_asa.py --limit 30 --delay 1.5 --output output/asa_social.json
python3 scrape_fca.py --limit 10 --output output/fca_warnings.json
python3 scrape_sec.py --limit 10 --scan-pool 25 --delay 1.5 --output output/sec_social.json
python3 run_mvp.py --asa-limit 30 --fca-limit 10 --sec-limit 10 --delay 1.5 --output-dir output
```

## IP Protection & Optional Proxy Support

There is **no hardcoded free public proxy** (random public proxies are unreliable and unsafe because they can intercept/tamper with traffic). Instead, two clean options are built in:

1. **Optional Proxy (`--proxy` or `PROXY_URL`):** Supports HTTP, HTTPS, and SOCKS5/SOCKS5h (via `httpx[socks]`):
   ```bash
   export PROXY_URL="socks5h://USER:PASS@HOST:PORT"   # e.g. Webshare free/paid tier
   python3 run_mvp.py
   ```
   Or pass it inline:
   ```bash
   python3 run_mvp.py --proxy "http://USER:PASS@HOST:PORT"
   ```
2. **Free GitHub Actions Runner (`.github/workflows/scrape.yml`):** Run the demo manually from the repo's **Actions** tab so requests originate from GitHub's ephemeral runner IP instead of your local computer (and optionally set a `PROXY_URL` repository secret). Outputs are uploaded as downloadable workflow artifacts (`offenses-50`).

## Data Sources & Extraction Logic

1. **UK ASA Financial Social-Media Rulings (`scrape_asa.py`)**
   - Combines ASA's **Financial products and services** topic (`EF4F5DCC-0530-4D6C-94DA8FA47FB1D616`) with all 3 native social-media `media_type` filters (`Social media (paid ad)`, `Social media (influencer or affiliate ad)`, `Social media (own site)`), plus checks the top 6 newer unfiltered Finance rulings to catch mis-tagged recent paid Facebook/Meta ads (such as Chart Prime Trading LLC and Finelo Ltd).
   - Uses a rolling 4-year UK `DD/MM/YYYY` date window (ISO `YYYY-MM-DD` returns HTTP 500 on ASA) and paginates via `/page-types/ruling_page/_filteredRuling/?...&page=N`.
   - Extracts `company_name` (legal entity before `t/a`), `brand_name` (trading name after `t/a` or from `Ad description`), `decision`, `cap_codes`, `is_paid_ad`, verbatim `offending_post_copy` (`Ad description`), and `violation_summary` (`Issue`).

2. **UK FCA Warning Notices (`scrape_fca.py`)**
   - Direct requests to `fca.org.uk` return HTTP 403 bot protection, so Phase 1 streams the official open **OpenSanctions `gb_fca_notices` FollowTheMoney feed** (`https://data.opensanctions.org/datasets/latest/gb_fca_notices/entities.ftm.json`).
   - Joins `LegalEntity` (name, aliases, websites, emails, phones, addresses, FCA warning URL) with `Sanction` (`listingDate`, authority) and flags any social-platform links/mentions.

3. **US SEC Litigation Releases (`scrape_sec.py`)**
   - Scans the 25 latest releases from SEC's live RSS feed (`https://www.sec.gov/enforcement-litigation/litigation-releases/rss`, with HTML index fallback) using `User-Agent: IntotheOpenResearch research@intotheopen.ai`.
   - Prioritizes releases mentioning social platforms or messaging apps (`facebook`, `instagram`, `tiktok`, `meta`, `x`, `twitter`, `linkedin`, `youtube`, `whatsapp`, `telegram`, `reddit`, `snapchat`, `"social media"`).
   - Extracts `company_name` and `related_entities` deterministically via corporate-suffix patterns from release titles first, then the opening release body when titles only name individuals.

## Unified Output Schema

| Field | Description | CSV Format |
|---|---|---|
| `source` | `asa_ruling`, `fca_warning`, or `sec_litigation` | string |
| `case_id` | e.g., `A26-1345625`, `gb-fca-ntc-...`, or `LR-26725` | string |
| `company_name` | Legal company/entity name when cleanly parseable | string |
| `brand_name` | Trading/brand name (e.g., `Brittania Bullion`, `ChartPrime`) | string |
| `company_source` | Provenance (`asa_heading`, `fca_opensanctions`, `sec_title`, `sec_body`, or `""`) | string |
| `related_entities` | All corporate entities / aliases extracted | `; `-separated |
| `title` | Ruling, warning, or release heading | string |
| `date` | ISO `YYYY-MM-DD` date | string |
| `decision` | `Upheld`, `Warning`, etc. | string |
| `is_paid_ad` | `True` if ruling/release indicates paid/sponsored promotion | boolean |
| `social_platforms` | Matched platforms (`instagram`, `tiktok`, `x`, `twitter`, `facebook`, `meta`, `linkedin`, `youtube`, `snapchat`, `whatsapp`, `telegram`, `reddit`) | `, `-separated |
| `social_handles` | Non-email `@handle` mentions | `, `-separated |
| `cap_codes` | ASA CAP/BCAP Code rules cited (e.g., `3.1`, `3.7`) | `, `-separated |
| `offending_post_copy` | Verbatim ASA `Ad description`, FCA websites/links, or SEC social excerpts | string |
| `violation_summary` | ASA `Issue` section or FCA warning summary | string |
| `url` | Canonical source URL (used for deduplication) | string |
| `raw_text` | Full paragraph-normalized text | string |

---

## Phase 2 Roadmap (Long-Term Production Build — Not Built Yet)

Once the team reviews the Phase 1 dataset, Phase 2 upgrades this prototype into an automated production pipeline:

1. **IP Isolation & Scheduling:** Run on scheduled GitHub Actions / cloud workers with optional proxy routing (`PROXY_URL` / Webshare `socks5h://`) instead of local machines.
2. **Additional / Licensed Financial Sources:** Expand beyond `gb_fca_notices` to licensed FCA data/API feeds, FCA Final/Decision Notices, and US FINRA Disciplinary Actions for commercial use.
3. **Structured LLM Extraction:** Pass `raw_text` (and PDF text via `PyMuPDF`) through a low-cost LLM with strict JSON schema output (e.g., Gemini Flash / Flash-Lite) to fill remaining company names, `company_domain`, `offense_category`, `violation_summary`, `social_platform`, `account_handle`, `quoted_post_copy`, `post_date_approx`, `offending_url`, and `is_paid_ad`.
4. **Social Account & Post Resolution Waterfall:**
   - Find missing handles/domains via Serper API, Companies House lookup (UK), + website footer scraping.
   - Pull live posts using managed scrapers (**Apify** actors) to avoid DIY anti-bot maintenance.
   - Query **Meta Ad Library API** (for UK/EU paid ads) and **Wayback Machine CDX API** for deleted posts.
   - Fall back to verbatim `quoted_post_copy` and embedded ruling PDF screenshots when posts have been wiped.
5. **Storage & Queueing:** Move from flat JSON/CSV to **PostgreSQL + `pgvector`** (e.g., Supabase) with a status-based worker queue (`ingested` -> `extracted` -> `account_resolved` -> `post_fetched`).
6. **Compliance / Legal Check:** Review FCA/FINRA terms of service and UK/EU GDPR rules on personal names before commercializing raw scraped data.
