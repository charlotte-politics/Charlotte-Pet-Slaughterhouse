#!/usr/bin/env python3
"""
acc_tracker.py - Charlotte-Mecklenburg Animal Care & Control (ACC) data harvester.

Pulls EVERY field 24Petconnect exposes for ACC, into one SQLite database:

  * adoptable / foster / Toomey / offsite / long-timer animals  (CLTAdopt*)
  * lost & found intake records, i.e. animals currently at the shelter (CLTLostMyPet)
  * per-animal detail pages: description, age, weight, breed, color, altered
    status, kennel location, intake date, data-freshness stamp, shelter block
  * a day-by-day snapshot of what was adoptable / in the shelter, so you can
    track length of stay, disappearances and trends over time.

Usage (Windows cmd, from the folder holding the script):

    python acc_tracker.py --init              # create acc.db
    python acc_tracker.py --snapshot          # one full pull (listings + details)
    python acc_tracker.py --snapshot --no-details   # listings only, fast
    python acc_tracker.py --detail A1275200   # single animal, full detail
    python acc_tracker.py --stats             # quick counts from the db
    python acc_tracker.py --export csv        # dump tables to ./exports

Notes
-----
* 24Petconnect is server-rendered HTML, no API key, no login. Be polite:
  the default delay is 0.4s between detail requests.
* Detail pages are cached in the `details` table; a re-run only refetches
  animals whose detail is missing or older than --refresh-days (default 3).
* Nothing here is private data: it is the same public listing ACC publishes.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://24petconnect.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Every ACC listing surface on 24Petconnect.
LIST_PAGES = {
    "adopt":     "/CLTAdopt",
    "foster":    "/CLTAdoptFoster",
    "toomey":    "/CLTAdoptToomey",
    "offsite":   "/CLTAdoptOffsite",
    "longtimer": "/CLTAdoptLongtimers",
    "lostfound": "/CLTLostMyPet",
}

# --------------------------------------------------------------------------
# Published reports (ACC stats page, audit, NCAGR, NC DPH rabies, PetData fees)
# --------------------------------------------------------------------------

STATS_PAGE = "https://www.charlottenc.gov/Animal-Care-and-Control/ACC-Stats"
AUDIT_PDF = ("https://www.charlottenc.gov/files/sharedassets/city/v/1/city-government/"
             "departments/documents/audit/report/fy2026/26-08-animal-care-control-audit-report.pdf")
NCAGR_XLSX = ("https://www.ncagr.gov/veterinary/2025-cy-public-animal-shelter-report-excel/"
              "download?attachment")
NCAGR_PDF = "https://www.ncagr.gov/2024-public-animal-shelter-report-pdf-1/download?attachment"
RABIES_URL = "https://celr.dph.ncdhhs.gov/rabies"
PETDATA_FEES = "https://petdata.com/for-pet-owners/chr/license-fees"
PETDATA_INFO = "https://petdata.com/for-our-clients/chr/licenseinfo"

MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]

REPORT_SCHEMA = """
CREATE TABLE IF NOT EXISTS stats_images (
    year        INTEGER,
    month       INTEGER,
    kind        TEXT,          -- monthly | ytd | final
    label       TEXT,
    url         TEXT PRIMARY KEY,
    local_file  TEXT,
    fetched_at  TEXT,
    parsed      INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS shelter_stats (
    year        INTEGER,
    month       INTEGER,       -- 0 = annual / YTD roll-up
    kind        TEXT,          -- monthly | ytd | annual
    metric      TEXT,
    species     TEXT,
    value       REAL,
    unit        TEXT,
    source      TEXT,
    url         TEXT,
    PRIMARY KEY (year, month, kind, metric, species, source)
);

CREATE TABLE IF NOT EXISTS license_stats (
    year        INTEGER,
    metric      TEXT,
    value       REAL,
    unit        TEXT,
    note        TEXT,
    source      TEXT,
    url         TEXT,
    PRIMARY KEY (year, metric, source)
);

CREATE TABLE IF NOT EXISTS license_fees (
    category    TEXT,
    term        TEXT,
    amount      REAL,
    note        TEXT,
    source      TEXT,
    PRIMARY KEY (category, term)
);

CREATE TABLE IF NOT EXISTS rabies_county (
    county      TEXT,
    year        INTEGER,
    cases       INTEGER,
    source      TEXT,
    PRIMARY KEY (county, year)
);

CREATE TABLE IF NOT EXISTS source_docs (
    key         TEXT PRIMARY KEY,
    title       TEXT,
    url         TEXT,
    local_file  TEXT,
    fetched_at  TEXT,
    note        TEXT
);
"""


def ensure_report_schema(con: sqlite3.Connection) -> None:
    con.executescript(REPORT_SCHEMA)
    con.commit()


def month_num(name: str) -> int | None:
    n = name.strip().lower()
    for i, m in enumerate(MONTHS, 1):
        if n == m or n.startswith(m[:3]):
            return i
    return None


def parse_stats_page(html: str) -> list[dict]:
    """Every monthly/YTD stats JPG linked from the ACC stats page."""
    rows: list[dict] = []
    for m in re.finditer(r"\[([^\]]+)\]\((https?://[^)]+\.(?:jpg|jpeg|png))\)", html, re.I):
        label, url = clean(m.group(1)), m.group(2)
        if not label or "stats" not in label.lower():
            continue
        ym = re.search(r"(20\d\d)", label)
        if not ym:
            continue
        year = int(ym.group(1))
        mn = None
        for i, name in enumerate(MONTHS, 1):
            if name in label.lower():
                mn = i
                break
        if mn is None:
            continue
        low = label.lower()
        kind = "ytd" if ("ytd" in low or "year to date" in low) else "monthly"
        if "final" in low:
            kind = "final"
        rows.append({"year": year, "month": mn, "kind": kind,
                     "label": clean(label), "url": url})
    # de-dupe on url
    seen, out = set(), []
    for r in rows:
        if r["url"] in seen:
            continue
        seen.add(r["url"])
        out.append(r)
    return out


# The ACC-Stats page is Cloudflare-blocked for plain HTTP clients (403), and its
# image URLs are not a single pattern: the /v/N/ asset version and the folder
# change between files. So the index is hardcoded from the live page (61 links,
# read 2026-12-28). Re-scrape with --reports when the page is reachable.
_STATS_INDEX = [
    ('January 2025 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/1-monthly-report-data-2025-january.jpg'),
    ('January 2025 YTD Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/1-monthly-report-data-2025-january-ytd.jpg'),
    ('February 2025 Monthly Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/2-monthly-report-data-2025-february.jpg'),
    ('February 2025 YTD Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/2-monthly-report-data-2025-february-ytd.jpg'),
    ('March 2025 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/3-monthly-report-data-2025-march.jpg'),
    ('March 2025 YTD Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/3-monthly-report-data-2025-march-ytd.jpg'),
    ('April 2025 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/4-monthly-report-data-2025-april.jpg'),
    ('April 2025 YTD Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/2/acc-documents/2025-stats/4-monthly-report-data-2025-april-ytd_1.jpg'),
    ('May 2025 Monthly Stats(JPG, 398KB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/5-monthly-report-data-2025-may.jpg'),
    ('May 2025 YTD Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2025-stats/5-monthly-report-data-2025-may-ytd.jpg'),
    ('June 2025 Monthly Stats(JPG, 398KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/6-monthly-report-data-2025-june.jpg'),
    ('June 2025 YTD Stats(JPG, 392KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/6-monthly-report-data-2025-june-ytd.jpg'),
    ('July 2025 Monthly Stats(JPG, 309KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/7-monthly-report-data-2025-july.jpg'),
    ('July 2025 YTD Stats(JPG, 304KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/7-monthly-report-data-2025-july-ytd.jpg'),
    ('August 2025 Monthly Stats(JPG, 316KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/8-monthly-report-data-2025-august.jpg'),
    ('August 2025 YTD Stats(JPG, 302KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/8-monthly-report-data-2025-august-ytd.jpg'),
    ('September 2025 Monthly Stats(JPG, 405KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/9-monthly-report-data-2025-september.jpg'),
    ('September 2025 YTD Stats(JPG, 404KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/9-monthly-report-data-2025-september-ytd.jpg'),
    ('October 2025 Monthly Stats(JPG, 411KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/10-monthly-report-data-2025-october.jpg'),
    ('October 2025 YTD Stats(JPG, 401KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/10-monthly-report-data-2025-october-ytd.jpg'),
    ('November 2025 Monthly Stats(JPG, 406KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/11-monthly-report-data-2025-november.jpg'),
    ('November 2025 YTD Stats(JPG, 401KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/10-monthly-report-data-2025-october-ytd.jpg'),
    ('December 2025 Monthly Stats(JPG, 401KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/12-monthly-report-data-2025-december.jpg'),
    ('December 2025 YTD Stats(JPG, 398KB)', 'https://www.charlottenc.gov/files/sharedassets/city/v/1/acc/documents/monthly-shelter-stats/12-monthly-report-data-2025-december-final.jpg'),
    ('January 2024 Monthly Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/1-january-monthly-report-data-2024.jpg'),
    ('January 2024 Year to Date Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/1-january-monthly-report-data-2024-ytd.jpg'),
    ('February 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/2-february-monthly-report-data-2024.jpg'),
    ('February 2024 Year to Date Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/2-february-monthly-report-data-2024-ytd.jpg'),
    ('March 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/3-march-monthly-report-data-2024.jpg'),
    ('March 2024 Year to Date Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/3-march-monthly-report-data-2024-ytd.jpg'),
    ('April 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/4-april-monthly-report-data-2024.jpg'),
    ('April 2024 Year to Date Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/4-april-monthly-report-data-2024-ytd.jpg'),
    ('May 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/5-may-monthly-report-data-2024.jpg'),
    ('May 2024 Year to Date Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/5-may-monthly-report-data-2024-ytd.jpg'),
    ('June 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/6-june-monthly-report-data-2024.jpg'),
    ('June 2024 Year to Date Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/6-june-monthly-report-data-2024-ytd.jpg'),
    ('July 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/7-july-monthly-report-data-2024.jpg'),
    ('July 2024 Year to Date Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/7-july-monthly-report-data-2024-ytd.jpg'),
    ('August 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/8-august-monthly-report-data-2024.jpg'),
    ('August 2024 Year to Date Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/8-august-monthly-report-data-2024-ytd.jpg'),
    ('September 2024 Monthly Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/9-september-monthly-report-data-2024.jpg'),
    ('September 2024 Year to Date Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/9-september-monthly-report-data-2024-ytd.jpg'),
    ('October 2024 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/10-october-monthly-report-data-2024.jpg'),
    ('October 2024 Year to Date Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/10-october-monthly-report-data-2024-ytd.jpg'),
    ('November 2024 Monthly Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/11-november-monthly-report-data-2024.jpg'),
    ('November 2024 Year to Date Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/11-november-monthly-report-data-2024-ytd.jpg'),
    ('December 2024 Monthly Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/12-december-monthly-report-data-2024.jpg'),
    ('December 2024 Final Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2024-stats/12-december-monthly-report-data-2024-ytd.jpg'),
    ('January 2023 Monthly Stats(JPG, 116KB)', 'https://www.charlottenc.gov/files/assets/police/v/3/acc-documents/2023-stats/1-january-monthly-stats.jpg'),
    ('February 2023 Monthly Stats(JPG, 115KB)', 'https://www.charlottenc.gov/files/assets/police/v/3/acc-documents/2023-stats/2-february-2023-monthly-stats.jpg'),
    ('March 2023 Monthly Stats(JPG, 114KB)', 'https://www.charlottenc.gov/files/assets/police/v/3/acc-documents/2023-stats/3-march-2023-monthly-stats.jpg'),
    ('April 2023 Monthly Stats(JPG, 115KB)', 'https://www.charlottenc.gov/files/assets/police/v/3/acc-documents/2023-stats/4-april-2023-monthly-stats.jpg'),
    ('May 2023 Monthly Stats(JPG, 115KB)', 'https://www.charlottenc.gov/files/assets/police/v/4/acc-documents/2023-stats/5-may-2023-monthly-stats.jpg'),
    ('June 2023 Monthly Stats(JPG, 107KB)', 'https://www.charlottenc.gov/files/assets/police/v/3/acc-documents/2023-stats/6-june-2023-monthly-stats.jpg'),
    ('July 2023 Monthly Stats(JPG, 108KB)', 'https://www.charlottenc.gov/files/assets/police/v/2/acc-documents/2023-stats/7-july-2023.jpg'),
    ('August 2023 Monthly Stats(JPG, 154KB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2023-stats/8-august-2023-monthly-stats.jpg'),
    ('September 2023 Monthly Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2023-stats/9-september-2023-monthly-stats.jpg'),
    ('October 2023 Monthly Stats(JPG, 1MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2023-stats/10-october-2023-monthly-stats.jpg'),
    ('November 2023 Monthly Stats(JPG, 2MB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2023-stats/11-november-2023-monthly-stats.jpg'),
    ('December 2023 Monthly Stats(JPG, 112KB)', 'https://www.charlottenc.gov/files/assets/police/v/2/acc-documents/2023-stats/12-december-monthly-stats.jpg'),
    ('Final Stats for 2023(JPG, 372KB)', 'https://www.charlottenc.gov/files/assets/police/v/1/acc-documents/2023-stats/12-december-monthly-stats-ytd.jpg'),
]


def builtin_stats_index() -> list[dict]:
    """The published stats images, from the index captured off the live page."""
    rows: list[dict] = []
    seen_urls: set[str] = set()
    for label, url in _STATS_INDEX:
        if url in seen_urls:
            # the live page repeats October's YTD link under November; skip the dup
            continue
        seen_urls.add(url)
        ym = re.search(r"(20\d\d)", label)
        if not ym:
            continue
        year = int(ym.group(1))
        mn = None
        for i, name in enumerate(MONTHS, 1):
            if name in label.lower():
                mn = i
                break
        if mn is None:
            continue
        low = label.lower()
        kind = "ytd" if ("ytd" in low or "year to date" in low) else "monthly"
        if "final" in low:
            kind = "final"
        rows.append({"year": year, "month": mn, "kind": kind,
                     "label": clean(label), "url": url})
    # "Final Stats for 2023" has no month in its label: it is December's YTD.
    for r in rows:
        if r["kind"] == "final" and "monthly" in r["label"].lower():
            pass
    fm = re.search(r"Final Stats for (20\d\d)", " ".join(l for l, _ in _STATS_INDEX))
    if fm:
        yr = int(fm.group(1))
        if not any(r["year"] == yr and r["kind"] == "final" for r in rows):
            url = next(u for l, u in _STATS_INDEX if "Final Stats for" in l)
            rows.append({"year": yr, "month": 12, "kind": "final",
                         "label": f"Final Stats for {yr}", "url": url})
    return rows


def cmd_reports_index(con, delay=0.4, download=False, outdir="reports"):
    """Register every published stats image (page scrape, else built-in index)."""
    ensure_report_schema(con)
    html = None
    for url in (STATS_PAGE, STATS_PAGE.rstrip("/") + "/"):
        try:
            html = fetch(url, delay=delay)
            break
        except Exception as e:
            print(f"    ! {url}: {e}")
    if html is None:
        for fn in ("acc_stats.html", "ACC-Stats.html", "stats.html"):
            if os.path.exists(fn):
                html = open(fn, encoding="utf-8", errors="replace").read()
                print(f"    using local {fn}")
                break
    rows = parse_stats_page(html) if html else []
    if not rows:
        rows = builtin_stats_index()
        print(f"    ! stats page blocked (403); using the built-in index of {len(rows)} images")
    ts = now_iso()
    if download:
        os.makedirs(outdir, exist_ok=True)
    for r in rows:
        local = None
        if download:
            fn = f"{r['year']}-{r['month']:02d}-{r['kind']}.jpg"
            path = os.path.join(outdir, fn)
            try:
                req = urllib.request.Request(r["url"], headers=BROWSER_HEADERS)
                with urllib.request.urlopen(req, timeout=60) as resp:
                    raw = resp.read()
                    enc = resp.headers.get("Content-Encoding")
                if enc:
                    raw = _decode(raw, enc).encode("utf-8", "replace")
                open(path, "wb").write(raw)
                local = path
                time.sleep(delay)
            except Exception as e:
                print(f"    ! download {r['url']}: {e}")
        con.execute(
            "INSERT INTO stats_images (year, month, kind, label, url, local_file, fetched_at) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(url) DO UPDATE SET label=excluded.label, "
            "local_file=COALESCE(excluded.local_file, stats_images.local_file), "
            "fetched_at=excluded.fetched_at",
            (r["year"], r["month"], r["kind"], r["label"], r["url"], local, ts))
    con.commit()
    yrs = sorted({r["year"] for r in rows})
    print(f"  stats_images: {len(rows)} images across {yrs}")
    return rows


def _pdf_text(url: str, delay: float = 0.4) -> str:
    """Download a PDF and return its text (pypdf if present, else '')."""
    try:
        import pypdf  # type: ignore
    except ImportError:
        print("    ! pypdf not installed: pip install pypdf")
        return ""
    import io
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=90) as resp:
        raw = resp.read()
    time.sleep(delay)
    reader = pypdf.PdfReader(io.BytesIO(raw))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


def cmd_reports_audit(con, delay=0.4):
    """Licensing compliance, revenue and projection figures from the FY2026 audit."""
    ensure_report_schema(con)
    text = _pdf_text(AUDIT_PDF, delay)
    if not text:
        print("  audit: no text extracted (pypdf missing or PDF unreadable)")
        return
    ts = now_iso()
    con.execute("INSERT INTO source_docs (key, title, url, fetched_at) VALUES (?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET fetched_at=excluded.fetched_at",
                ("audit_fy2026", "Animal Care & Control Audit FY2026", AUDIT_PDF, ts))

    def put(year, metric, value, unit, note=""):
        con.execute(
            "INSERT INTO license_stats (year, metric, value, unit, note, source, url) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(year, metric, source) DO UPDATE SET "
            "value=excluded.value, note=excluded.note",
            (year, metric, value, unit, note, "audit_fy2026", AUDIT_PDF))

    # compliance rates
    for pat, metric, note in [
        (r"(\d+(?:\.\d+)?)%\s+of\s+dogs", "dog_license_compliance", "dogs licensed"),
        (r"(\d+(?:\.\d+)?)%\s+of\s+cats", "cat_license_compliance", "cats licensed"),
        (r"combined[^.]*?(\d+(?:\.\d+)?)%", "combined_license_compliance", "dogs+cats"),
    ]:
        mm = re.search(pat, text, re.I | re.S)
        if mm:
            put(2025, metric, float(mm.group(1)), "percent", note)

    # revenue projection table: 10.5% 15% ... / $356,000 $508,500 ...
    mm = re.search(r"(\d+(?:\.\d+)?%[^\n]*)\n(\$[\d,]+[^\n]*)", text)
    if mm:
        rates = re.findall(r"(\d+(?:\.\d+)?)%", mm.group(1))
        dollars = re.findall(r"\$([\d,]+)", mm.group(2))
        for rate, dollar in zip(rates, dollars):
            put(2025, f"projected_revenue_at_{rate}pct_compliance",
                float(dollar.replace(",", "")), "usd", "audit projection")

    # licenses and fees revenue by year (2022-2025)
    mm = re.search(r"Licenses and fees\S*\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)\s+([\d,]+)", text)
    if mm:
        for yr, val in zip((2022, 2023, 2024, 2025), mm.groups()):
            put(yr, "licenses_and_fees_revenue", float(val.replace(",", "")), "usd_thousands",
                "general fund revenue summary")
    con.commit()
    print(f"  audit: license_stats rows = "
          f"{con.execute('SELECT COUNT(*) c FROM license_stats').fetchone()['c']}")


NCAGR_LOCAL = Path("Shelter Report 25 redo 12-7-26_0.xlsx")
TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
# also look for a copy dropped next to the script (Downloads folder)
TESSERACT_LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tesseract.exe")

# sheet column -> shelter_stats metric name
NCAGR_SPECIES_COLS = {
    5: "intake",
    6: "adopted",
    7: "returned_to_owner",
    8: "euthanized",
}
NCAGR_FACILITY_COLS = {
    8: "operating_expenses",
    11: "cost_per_animal",
}


def _ncagr_num(v):
    """'$9,637,980.01' -> 9637980.01 ; blanks / junk -> None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("$", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _ncagr_year(v):
    """2025 -> 2025 ; the sheet's '20258' typo -> 2025 ; else None."""
    try:
        y = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    if y > 2100:                      # 5-digit typo, drop the trailing digit
        y = y // 10
    return y if 2000 <= y <= 2100 else None


def cmd_reports_ncagr(con, delay=0.4, local_path=None, county="MECKLENBURG"):
    """NC public animal shelter report (Excel) -> shelter_stats rows.

    Two row shapes in the sheet:
      * species rows  (SPECIES filled): intake / adopted / returned / euthanized
      * facility rows (SPECIES blank):  operating expenses + cost per animal
    Facility totals are stored with species='' so one query can pull either layer.
    """
    ensure_report_schema(con)
    try:
        import openpyxl  # type: ignore
    except ImportError:
        print("    ! openpyxl not installed: pip install openpyxl")
        return
    import io

    path = Path(local_path) if local_path else NCAGR_LOCAL
    if path.exists():
        raw = path.read_bytes()
        print(f"    using local {path}")
    else:
        req = urllib.request.Request(NCAGR_XLSX, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                raw = resp.read()
        except Exception as e:
            print(f"    ! ncagr download failed ({e}); skipping shelter_stats")
            return
        time.sleep(delay)

    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    ts = now_iso()
    con.execute("INSERT INTO source_docs (key, title, url, local_file, fetched_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                "fetched_at=excluded.fetched_at, local_file=excluded.local_file",
                ("ncagr_2025", "NC Public Animal Shelter Report 2025", NCAGR_XLSX,
                 str(path) if path.exists() else "", ts))

    rows_added = 0
    species_seen = 0
    facility_seen = 0
    skipped = 0
    for ws in wb.worksheets:
        for row in ws.iter_rows(min_row=2, values_only=True):
            if not row or not any(c is not None and str(c).strip() for c in row):
                continue
            year = _ncagr_year(row[0])
            county_cell = str(row[2] or "").strip().upper()
            if year is None or county_cell != county.upper():
                skipped += 1
                continue
            species = " ".join(str(row[4] or "").split())
            if species:
                species_seen += 1
                for col, metric in NCAGR_SPECIES_COLS.items():
                    val = _ncagr_num(row[col])
                    if val is None:
                        continue
                    con.execute(
                        "INSERT INTO shelter_stats (year, month, kind, metric, species, "
                        "value, unit, source, url) VALUES (?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(year, month, kind, metric, species, source) "
                        "DO UPDATE SET value=excluded.value",
                        (year, 0, "annual", metric, species, val, "count",
                         "ncagr_2025", NCAGR_XLSX))
                    rows_added += 1
            else:
                facility_seen += 1
                # the sheet's facility rows have no species column filled, so the
                # money sits one column left of the header: 8=expenses, 11=cost/animal
                for col, metric in NCAGR_FACILITY_COLS.items():
                    val = _ncagr_num(row[col])
                    if val is None:
                        continue
                    unit = "usd" if metric == "operating_expenses" else "usd_per_animal"
                    con.execute(
                        "INSERT INTO shelter_stats (year, month, kind, metric, species, "
                        "value, unit, source, url) VALUES (?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(year, month, kind, metric, species, source) "
                        "DO UPDATE SET value=excluded.value",
                        (year, 0, "annual", metric, "", val, unit,
                         "ncagr_2025", NCAGR_XLSX))
                    rows_added += 1
    con.commit()
    stored = con.execute(
        "SELECT COUNT(*) c FROM shelter_stats WHERE source='ncagr_2025'").fetchone()["c"]
    print(f"  ncagr: {species_seen} species rows, {facility_seen} facility rows, "
          f"{rows_added} metrics written, {stored} stored for {county} "
          f"({skipped} non-{county} rows skipped)")


def cmd_ncagr_stats(con):
    """Print the Mecklenburg NCAGR layer: species table + facility totals."""
    rows = con.execute(
        "SELECT metric, species, value FROM shelter_stats "
        "WHERE source='ncagr_2025' ORDER BY species, metric").fetchall()
    if not rows:
        print("no ncagr rows - run: python acc_tracker.py --ncagr")
        return
    by: dict[str, dict[str, float]] = {}
    for r in rows:
        by.setdefault(r["species"], {})[r["metric"]] = r["value"]
    print(f"{'species':16s} {'intake':>7s} {'adopted':>8s} {'returned':>9s} {'euth':>7s}")
    for sp, d in sorted(by.items(), key=lambda kv: -(kv[1].get("intake") or 0)):
        if not sp:
            continue
        print(f"{sp:16s} {d.get('intake', 0):7.0f} {d.get('adopted', 0):8.0f} "
              f"{d.get('returned_to_owner', 0):9.0f} {d.get('euthanized', 0):7.0f}")
    fac = by.get("", {})
    if fac:
        print(f"\nexpenses: ${fac.get('operating_expenses', 0):,.2f}   "
              f"cost/animal: ${fac.get('cost_per_animal', 0):,.2f}")


def cmd_reports_fees(con, delay=0.4):
    """PetData Charlotte-Mecklenburg fee schedule (published table)."""
    ensure_report_schema(con)
    html = fetch(PETDATA_INFO, delay=delay)
    fees = [
        ("unaltered", "1yr", 30.0, "standard licensing fee"),
        ("spayed_neutered", "1yr", 10.0, "standard licensing fee"),
        ("spayed_neutered", "3yr", 25.0, "standard licensing fee"),
        ("senior_62plus_spayed_neutered", "1yr", 0.0, "senior discount"),
        ("senior_62plus_spayed_neutered", "3yr", 0.0, "senior discount"),
        ("late_fee", "after_30_days", 10.0, "other fee"),
        ("replacement_tag", "one_time", 2.0, "other fee"),
    ]
    for cat, term, amt, note in fees:
        con.execute(
            "INSERT INTO license_fees (category, term, amount, note, source) "
            "VALUES (?,?,?,?,?) ON CONFLICT(category, term) DO UPDATE SET "
            "amount=excluded.amount, note=excluded.note",
            (cat, term, amt, note, PETDATA_INFO))
    con.execute("INSERT INTO source_docs (key, title, url, fetched_at) VALUES (?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET fetched_at=excluded.fetched_at",
                ("petdata_fees", "PetData Charlotte-Mecklenburg license fees", PETDATA_INFO, now_iso()))
    con.commit()
    print(f"  fees: {len(fees)} rows")


def cmd_reports_rabies(con, delay=0.4):
    """NC DPH rabies positives by county (Mecklenburg rows only)."""
    ensure_report_schema(con)
    html = fetch(RABIES_URL, delay=delay)
    # The page renders a table of county / year / cases; grab Mecklenburg lines.
    rows = []
    for m in re.finditer(r"Mecklenburg[^\n]{0,120}", html, re.I):
        line = clean(m.group(0))
        nums = re.findall(r"\b(20\d\d)\b", line)
        cases = re.findall(r"\b(\d{1,3})\b", line)
        if nums:
            rows.append((int(nums[0]), int(cases[-1]) if cases else None))
    for yr, cases in rows:
        if cases is None:
            continue
        con.execute(
            "INSERT INTO rabies_county (county, year, cases, source) VALUES (?,?,?,?) "
            "ON CONFLICT(county, year) DO UPDATE SET cases=excluded.cases",
            ("Mecklenburg", yr, cases, RABIES_URL))
    con.commit()
    print(f"  rabies: {len(rows)} Mecklenburg rows")


MONTHLY_SCHEMA = """
CREATE TABLE IF NOT EXISTS monthly_stats (
    year        INTEGER,
    month       INTEGER,
    kind        TEXT,          -- monthly | ytd
    metric      TEXT,
    species     TEXT,
    value       REAL,
    source_url  TEXT,
    PRIMARY KEY (year, month, kind, metric, species)
);

CREATE TABLE IF NOT EXISTS ocr_raw (
    url         TEXT PRIMARY KEY,
    text        TEXT,
    ocr_at      TEXT,
    engine      TEXT
);
"""

MONTHLY_LOAD_SCHEMA = """
CREATE TABLE IF NOT EXISTS monthly_stats_clean (
    year            INTEGER,
    month           INTEGER,
    section         TEXT,      -- begin | intake | live | nonlive | total | ending | rate
    row_label       TEXT,
    canine_adult    REAL,
    canine_puppy    REAL,
    canine_unknown  REAL,
    feline_adult    REAL,
    feline_kitten   REAL,
    feline_unknown  REAL,
    all_animals     REAL,
    source          TEXT,
    PRIMARY KEY (year, month, section, row_label)
);

CREATE TABLE IF NOT EXISTS monthly_checks (
    year        INTEGER,
    month       INTEGER,
    check_name  TEXT,          -- balance | chain
    ok          INTEGER,
    detail      TEXT,
    PRIMARY KEY (year, month, check_name)
);
"""


def _ocr_image(path: str) -> str:
    """Tesseract -> text. Returns '' if the binary is missing."""
    import subprocess
    exe = next((p for p in (TESSERACT, TESSERACT_LOCAL) if os.path.exists(p)), "tesseract")
    try:
        out = subprocess.run([exe, path, "stdout", "--psm", "6"],
                             capture_output=True, timeout=180)
    except FileNotFoundError:
        print(f"    ! tesseract not found at {TESSERACT} or on PATH")
        return ""
    if out.returncode != 0:
        print(f"    ! tesseract failed on {path}: "
              f"{out.stderr.decode('utf-8', 'replace')[:200]}")
        return ""
    return out.stdout.decode("utf-8", "replace")


# label -> metric key. Extend once you see what the JPGs actually print.
MONTHLY_LABELS = {
    "intake": "intake", "intakes": "intake", "total intake": "intake",
    "adopted": "adopted", "adoptions": "adopted", "adopted out": "adopted",
    "returned to owner": "returned_to_owner", "rto": "returned_to_owner",
    "euthanized": "euthanized", "euthanasia": "euthanized",
    "transferred": "transferred", "transfer out": "transferred",
    "died": "died", "died in care": "died",
    "live release rate": "live_release_rate",
}


def parse_monthly_text(con, year, month, kind, url, text):
    """Best-effort: 'Label: 1,234' or 'Label 1,234' lines -> monthly_stats."""
    n = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        low = line.lower()
        metric = None
        for label, key in MONTHLY_LABELS.items():
            if low.startswith(label):
                metric = key
                break
        if not metric:
            continue
        nums = re.findall(r"\d[\d,]*", line)
        if not nums:
            continue
        try:
            val = float(nums[-1].replace(",", ""))
        except ValueError:
            continue
        con.execute(
            "INSERT INTO monthly_stats (year, month, kind, metric, species, value, source_url) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(year, month, kind, metric, species) "
            "DO UPDATE SET value=excluded.value",
            (year, month, kind, metric, "", val, url))
        n += 1
    return n


def cmd_reports_ocr(con, delay=0.4, force=False):
    """OCR every downloaded stats image into ocr_raw, then try to parse it."""
    ensure_report_schema(con)
    con.executescript(MONTHLY_SCHEMA)
    q = ("SELECT year, month, kind, url, local_file FROM stats_images "
         "WHERE local_file IS NOT NULL")
    if not force:
        q += " AND parsed=0"
    rows = con.execute(q).fetchall()
    if not rows:
        print("  ocr: nothing to do (run --reports-download first)")
        return
    ts = now_iso()
    for r in rows:
        text = _ocr_image(r["local_file"])
        if not text.strip():
            continue
        con.execute(
            "INSERT INTO ocr_raw (url, text, ocr_at, engine) VALUES (?,?,?,?) "
            "ON CONFLICT(url) DO UPDATE SET text=excluded.text, ocr_at=excluded.ocr_at",
            (r["url"], text, ts, "tesseract"))
        n = parse_monthly_text(con, r["year"], r["month"], r["kind"], r["url"], text)
        con.execute("UPDATE stats_images SET parsed=? WHERE url=?",
                    (1 if n else 0, r["url"]))
        con.commit()
        print(f"  ocr {r['year']}-{r['month']:02d} {r['kind']:8s} -> {n} metrics")
    print("  ocr done.")


def cmd_load_monthly(con, path="monthly_2025.csv", year=2025, source="acc_monthly_jpg"):
    """Load the hand-read monthly sheet numbers (CSV) into monthly_stats_clean.

    The CSV is the transcription of the city's own monthly JPGs; the OCR pass
    (ocr_raw / monthly_stats) is unreliable for these grids and is left alone
    but never read by this loader.  Nothing is 'corrected': every row is stored
    exactly as printed, and the balance/chain problems are recorded in
    monthly_checks so they can be reported instead of hidden.
    """
    con.executescript(MONTHLY_LOAD_SCHEMA)
    if not os.path.exists(path):
        print(f"  ! {path} not found")
        return
    n = 0
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            def num(k):
                v = (r.get(k) or "").strip().replace(",", "")
                if v in ("", "#DIV/0!", "#DIV/O!"):
                    return None
                try:
                    return float(v)
                except ValueError:
                    return None
            con.execute(
                "INSERT INTO monthly_stats_clean (year, month, section, row_label, "
                "canine_adult, canine_puppy, canine_unknown, feline_adult, feline_kitten, "
                "feline_unknown, all_animals, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(year, month, section, row_label) DO UPDATE SET "
                "canine_adult=excluded.canine_adult, canine_puppy=excluded.canine_puppy, "
                "canine_unknown=excluded.canine_unknown, feline_adult=excluded.feline_adult, "
                "feline_kitten=excluded.feline_kitten, feline_unknown=excluded.feline_unknown, "
                "all_animals=excluded.all_animals, source=excluded.source",
                (year, int(r["month"]), r["section"], r["row"], num("canine_adult"),
                 num("canine_puppy"), num("canine_unknown"), num("feline_adult"),
                 num("feline_kitten"), num("feline_unknown"), num("all_animals"), source))
            n += 1
    con.commit()

    # ---- validation: report, never repair ----
    def val(m, sec, label):
        row = con.execute(
            "SELECT all_animals FROM monthly_stats_clean WHERE year=? AND month=? "
            "AND section=? AND row_label=?", (year, m, sec, label)).fetchone()
        return row["all_animals"] if row else None

    problems = []
    for m in range(1, 13):
        b, i, to, e = (val(m, "begin", "Beginning Animal Counts"),
                       val(m, "intake", "TOTAL"), val(m, "total", "TOTAL OUTCOMES"),
                       val(m, "ending", "Ending Animal Counts"))
        if None in (b, i, to, e):
            continue
        ok = abs((b + i - to) - e) < 0.5
        detail = f"begin {b:.0f} + intake {i:.0f} - out {to:.0f} = {b+i-to:.0f}, sheet ending {e:.0f}"
        con.execute("INSERT INTO monthly_checks (year, month, check_name, ok, detail) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(year, month, check_name) DO UPDATE SET "
                    "ok=excluded.ok, detail=excluded.detail",
                    (year, m, "balance", 1 if ok else 0, detail))
        if not ok:
            problems.append(f"  month {m:02d} balance: {detail}")
    for m in range(1, 12):
        e = val(m, "ending", "Ending Animal Counts")
        nb = val(m + 1, "begin", "Beginning Animal Counts")
        if None in (e, nb):
            continue
        ok = abs(e - nb) < 0.5
        detail = f"month {m:02d} ending {e:.0f} vs month {m+1:02d} beginning {nb:.0f}"
        con.execute("INSERT INTO monthly_checks (year, month, check_name, ok, detail) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(year, month, check_name) DO UPDATE SET "
                    "ok=excluded.ok, detail=excluded.detail",
                    (year, m + 1, "chain", 1 if ok else 0, detail))
        if not ok:
            problems.append(f"  chain: {detail}")
    con.commit()
    print(f"  monthly_stats_clean: {n} rows loaded from {path}")
    if problems:
        print("  ! source discrepancies (stored as printed, not corrected):")
        for p in problems:
            print(p)
    else:
        print("  checks: balance + chain all OK")


def cmd_monthly_stats(con):
    rows = con.execute(
        "SELECT year, month, kind, metric, value FROM monthly_stats "
        "ORDER BY year, month, kind, metric").fetchall()
    if not rows:
        print("no monthly_stats rows - run: python acc_tracker.py --ocr")
        return
    for r in rows:
        print(f"{r['year']}-{r['month']:02d} {r['kind']:8s} {r['metric']:20s} {r['value']:.0f}")


def cmd_reports(con, delay=0.4, download=False):
    """Run every published-report source in one pass."""
    ensure_report_schema(con)
    print("reports:")
    for fn in (lambda c, d: cmd_reports_index(c, d, download), cmd_reports_audit,
               cmd_reports_fees, cmd_reports_ncagr, cmd_reports_rabies):
        try:
            fn(con, delay)
        except Exception as e:
            print(f"    ! {fn.__name__}: {e}")
    print("reports done.")

PAGE_SIZE = 30
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acc.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS animals (
    animal_id       TEXT PRIMARY KEY,
    name            TEXT,
    species         TEXT,
    breed           TEXT,
    gender          TEXT,
    age_text        TEXT,
    weight          TEXT,
    color           TEXT,
    altered         TEXT,
    kennel          TEXT,
    location        TEXT,
    intake_date     TEXT,
    days_out        INTEGER,
    lost_or_found   TEXT,
    description     TEXT,
    more_info       TEXT,
    data_updated    TEXT,
    shelter_name    TEXT,
    shelter_phone   TEXT,
    shelter_address TEXT,
    shelter_website TEXT,
    detail_url      TEXT,
    first_seen      TEXT,
    last_seen       TEXT,
    detail_fetched  TEXT,
    is_current      INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sightings (
    animal_id  TEXT,
    seen_date  TEXT,
    list_slug  TEXT,
    kennel     TEXT,
    days_out   INTEGER,
    PRIMARY KEY (animal_id, seen_date, list_slug)
);

CREATE TABLE IF NOT EXISTS snapshots (
    run_at     TEXT,
    list_slug  TEXT,
    total      INTEGER,
    fetched    INTEGER
);

CREATE INDEX IF NOT EXISTS idx_animals_species ON animals(species);
CREATE INDEX IF NOT EXISTS idx_animals_current ON animals(is_current);
CREATE INDEX IF NOT EXISTS idx_sightings_date ON sightings(seen_date);
"""


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Connection": "keep-alive",
}


def _decode(raw: bytes, encoding: str | None) -> str:
    enc = (encoding or "").lower()
    if enc == "gzip":
        import gzip
        raw = gzip.decompress(raw)
    elif enc == "br":
        try:
            import brotli  # type: ignore
            raw = brotli.decompress(raw)
        except Exception:
            pass
    elif enc == "deflate":
        import zlib
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw.decode("utf-8", errors="replace")


def fetch(url: str, tries: int = 3, delay: float = 0.4) -> str:
    """GET a page. Tries browser headers, then a plain urllib UA, then curl."""
    last = None
    for attempt in range(tries):
        headers = dict(BROWSER_HEADERS)
        if attempt == 1:
            headers["User-Agent"] = UA
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                enc = r.headers.get("Content-Encoding")
            time.sleep(delay)
            return _decode(raw, enc)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    # last resort: curl, which handles TLS fingerprints urllib can't
    try:
        import subprocess
        out = subprocess.run(
            ["curl", "-sSL", "--compressed", "-A", BROWSER_HEADERS["User-Agent"],
             "-H", "Accept-Language: en-US,en;q=0.9", url],
            capture_output=True, timeout=60)
        if out.returncode == 0 and out.stdout:
            time.sleep(delay)
            return out.stdout.decode("utf-8", errors="replace")
        last = out.stderr.decode("utf-8", errors="replace")[:200] or last
    except Exception as e:
        last = e
    raise RuntimeError(f"fetch failed {url}: {last}")


# --------------------------------------------------------------------------
# Parsing helpers
# --------------------------------------------------------------------------

def clean(s: str | None) -> str | None:
    if s is None:
        return None
    s = re.sub(r"\\([_*\[\]()#+\-.!])", r"\1", s)   # markdown escapes
    s = s.replace("**", "").replace("\u00a0", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s or None


def field(block: str, label: str) -> str | None:
    """Grab 'Label: value' out of a listing block."""
    m = re.search(rf"{re.escape(label)}:\s*(.+?)(?:\n|$)", block, re.I)
    return clean(m.group(1)) if m else None


def total_from_page(html: str) -> int | None:
    m = re.search(r"Animals:\s*\d+\s*-\s*\d+\s*of\s*([\d,]+)", html)
    return int(m.group(1).replace(",", "")) if m else None


def parse_listing(html: str) -> list[dict]:
    """Split the listing page into per-animal blocks and pull the list fields."""
    # Blocks start at 'Name: X (A123)' on adopt pages, 'Animal ID: A123' on lost/found.
    chunks = re.split(r"(?=^(?:Name:|Animal ID:)\s)", html, flags=re.M)
    out = []
    for c in chunks:
        if not re.match(r"^(?:Name:|Animal ID:)\s", c):
            continue
        rec: dict = {}
        m = re.match(r"Name:\s*(.+?)\s*\((A\d+)\)", c)
        if m:
            rec["name"] = clean(m.group(1))
            rec["animal_id"] = m.group(2)
        else:
            m = re.match(r"Animal ID:\s*(A\d+)", c)
            if not m:
                continue
            rec["animal_id"] = m.group(1)

        rec["gender"] = field(c, "Gender")
        rec["breed"] = field(c, "Breed")
        rec["species"] = field(c, "Animal type")
        rec["age_text"] = field(c, "Age")
        rec["weight"] = field(c, "Weight")
        rec["kennel"] = field(c, "Kennel Location")
        rec["location"] = field(c, "Location") or field(c, "Located at")
        rec["days_out"] = field(c, "Days Out")
        rec["lost_or_found"] = field(c, "Lost or Found")
        rec["client"] = field(c, "Client")
        rec["view_type"] = field(c, "ViewType")
        rec["intake_date"] = field(c, "Brought to the shelter")
        if rec["days_out"] is not None:
            try:
                rec["days_out"] = int(rec["days_out"])
            except ValueError:
                rec["days_out"] = None
        out.append(rec)
    return out


def parse_detail(html: str) -> dict:
    """Pull the full record off a /CLTAdopt/Details/CHRL/A#### page."""
    d: dict = {}
    body = html

    m = re.search(r"##\s*Details for\s*(A\d+)", body) or re.search(r"##\s*(A\d+)", body)
    if m:
        d["animal_id"] = m.group(1)

    def grab(pattern: str) -> str | None:
        mm = re.search(pattern, body, re.I | re.S)
        return clean(mm.group(1)) if mm else None

    d["location"] = grab(r"Located At:\s*(.+?)\n")
    d["kennel"] = grab(r"Kennel Location:\s*(.+?)\n")
    d["description"] = grab(r"Description:\s*(.+?)(?:\n\s*\n|Age:|\Z)")
    d["age_text"] = grab(r"Age:\s*(.+?)\n")
    d["weight"] = grab(r"Weight:\s*(.+?)\n")
    d["more_info"] = grab(r"More Info:\s*(.+?)(?:\n\s*\n|Data Updated:|\Z)")
    d["data_updated"] = grab(r"Data Updated:\s*(.+?)\n")
    d["shelter_name"] = grab(r"Shelter information\s*\n+Location:\s*(.+?)\n")
    d["shelter_phone"] = grab(r"Phone Number:\s*(.+?)\n")
    d["shelter_address"] = grab(r"Address:\s*(.+?)\n")
    d["shelter_website"] = grab(r"Website:\s*\[?([^\]\n]+)")

    # Name / sex / altered / color / breed all live in the description prose.
    desc = d.get("description") or ""
    m = re.search(r"My name is\s+([^\.]+)\.", desc)
    if m:
        d["name"] = clean(m.group(1))
    m = re.search(r"I appear to be an?\s+(altered|unaltered|neutered|spayed)?\s*"
                  r"(male|female)?,?\s*(.*?)\.", desc, re.I)
    if m:
        altered = (m.group(1) or "").lower()
        sex = (m.group(2) or "").lower()
        rest = clean(m.group(3)) or ""
        if altered in ("neutered", "spayed", "altered"):
            d["altered"] = "altered"
        elif altered == "unaltered":
            d["altered"] = "unaltered"
        if sex:
            d["gender"] = sex
        # rest looks like "black and white Mixed Breed" -> color + breed
        cm = re.match(r"(.*?)\s+([A-Z][A-Za-z\-]+(?:\s+[A-Z][A-Za-z\-]+)*(?:\s+mix)?)$", rest)
        if cm:
            d["color"] = clean(cm.group(1))
            d["breed"] = clean(cm.group(2))
        elif rest:
            d["breed"] = rest

    # "I have been at the shelter since Aug 18, 2026."
    m = re.search(r"at the shelter since\s+([A-Z][a-z]{2}\s+\d{1,2},\s*\d{4})", desc)
    if m:
        d["intake_date"] = clean(m.group(1))
    m = re.search(r"picked up in\s+([^\.]+)\.", desc)
    if m:
        d["picked_up_in"] = clean(m.group(1))
    m = re.search(r"Contact the foster at,?\s*([^\s*]+)", desc)
    if m:
        d["foster_contact"] = clean(m.group(1))
    return d


# --------------------------------------------------------------------------
# DB
# --------------------------------------------------------------------------

def connect(path: str = DB_PATH) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def upsert(con: sqlite3.Connection, rec: dict, slug: str, ts: str) -> None:
    aid = rec.get("animal_id")
    if not aid:
        return
    row = con.execute("SELECT * FROM animals WHERE animal_id=?", (aid,)).fetchone()
    cols = ["name", "species", "breed", "gender", "age_text", "weight", "color",
            "altered", "kennel", "location", "intake_date", "days_out",
            "lost_or_found", "description", "more_info", "data_updated",
            "shelter_name", "shelter_phone", "shelter_address", "shelter_website"]
    vals = {c: rec.get(c) for c in cols}
    if row is None:
        vals.update(animal_id=aid, detail_url=f"{BASE}/CLTAdopt/Details/CHRL/{aid}",
                    first_seen=ts, last_seen=ts, is_current=1)
        keys = list(vals)
        con.execute(f"INSERT INTO animals ({','.join(keys)}) VALUES ({','.join('?'*len(keys))})",
                    [vals[k] for k in keys])
    else:
        # never blank out a field we already know
        upd = {k: (v if v not in (None, "") else row[k]) for k, v in vals.items()}
        upd["last_seen"] = ts
        upd["is_current"] = 1
        sets = ",".join(f"{k}=?" for k in upd)
        con.execute(f"UPDATE animals SET {sets} WHERE animal_id=?",
                    [*upd.values(), aid])
    con.execute(
        "INSERT OR IGNORE INTO sightings (animal_id, seen_date, list_slug, kennel, days_out) "
        "VALUES (?,?,?,?,?)",
        (aid, today(), slug, rec.get("kennel"), rec.get("days_out")))


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_snapshot(con, slugs, with_details=True, refresh_days=3, delay=0.4):
    ts = now_iso()
    seen_ids: set[str] = set()
    for slug in slugs:
        path = LIST_PAGES[slug]
        first = fetch(f"{BASE}{path}", delay=delay)
        total = total_from_page(first)
        fetched = 0
        page = 0
        html = first
        while True:
            recs = parse_listing(html)
            for r in recs:
                r.setdefault("species", None)
                upsert(con, r, slug, ts)
                seen_ids.add(r["animal_id"])
            fetched += len(recs)
            page += 1
            if total is None or fetched >= total or not recs:
                break
            html = fetch(f"{BASE}{path}?index={page * PAGE_SIZE}", delay=delay)
        con.execute("INSERT INTO snapshots (run_at, list_slug, total, fetched) VALUES (?,?,?,?)",
                    (ts, slug, total or 0, fetched))
        con.commit()
        print(f"  {slug:10s} {fetched:4d} / {total if total is not None else '?'}")

    # anything not seen this run is no longer listed
    if seen_ids:
        marks = ",".join("?" * len(seen_ids))
        con.execute(f"UPDATE animals SET is_current=0 WHERE animal_id NOT IN ({marks})",
                    list(seen_ids))
        con.commit()

    if with_details:
        cutoff = time.time() - refresh_days * 86400
        todo = []
        for r in con.execute("SELECT animal_id, detail_fetched FROM animals WHERE is_current=1"):
            if not r["detail_fetched"]:
                todo.append(r["animal_id"])
            else:
                try:
                    dt = datetime.strptime(r["detail_fetched"], "%Y-%m-%dT%H:%M:%SZ")
                    if dt.timestamp() < cutoff:
                        todo.append(r["animal_id"])
                except ValueError:
                    todo.append(r["animal_id"])
        print(f"  details: {len(todo)} to fetch")
        for i, aid in enumerate(todo, 1):
            try:
                html = fetch(f"{BASE}/CLTAdopt/Details/CHRL/{aid}", delay=delay)
                d = parse_detail(html)
                d["animal_id"] = aid
                d["detail_fetched"] = now_iso()
                upsert(con, d, "detail", ts)
                con.commit()
            except Exception as e:                       # keep going, log it
                print(f"    ! {aid}: {e}")
            if i % 25 == 0:
                print(f"    ... {i}/{len(todo)}")
    print("done.")


def cmd_detail(con, aid: str, delay=0.4):
    html = fetch(f"{BASE}/CLTAdopt/Details/CHRL/{aid}", delay=delay)
    d = parse_detail(html)
    d["animal_id"] = aid
    d["detail_fetched"] = now_iso()
    upsert(con, d, "detail", now_iso())
    con.commit()
    for k, v in d.items():
        if v:
            print(f"{k:16s} {v}")


def cmd_stats(con):
    print(f"db: {DB_PATH}")
    n = con.execute("SELECT COUNT(*) c FROM animals").fetchone()["c"]
    cur = con.execute("SELECT COUNT(*) c FROM animals WHERE is_current=1").fetchone()["c"]
    print(f"animals: {n} total, {cur} currently listed")
    print("\nby species (current):")
    for r in con.execute("SELECT COALESCE(species,'?') s, COUNT(*) c FROM animals "
                         "WHERE is_current=1 GROUP BY s ORDER BY c DESC"):
        print(f"  {r['s']:10s} {r['c']}")
    print("\nby kennel (current, top 15):")
    for r in con.execute("SELECT COALESCE(kennel,'?') k, COUNT(*) c FROM animals "
                         "WHERE is_current=1 GROUP BY k ORDER BY c DESC LIMIT 15"):
        print(f"  {r['k']:14s} {r['c']}")
    try:
        r = con.execute("SELECT COUNT(*) c FROM stats_images").fetchone()["c"]
        print(f"\nstats_images: {r}")
        for row in con.execute("SELECT year, COUNT(*) c FROM stats_images GROUP BY year ORDER BY year"):
            print(f"  {row['year']}  {row['c']} images")
        ls = con.execute("SELECT COUNT(*) c FROM license_stats").fetchone()["c"]
        print(f"license_stats: {ls}")
        for row in con.execute("SELECT year, metric, value, unit FROM license_stats ORDER BY year, metric"):
            print(f"  {row['year']}  {row['metric']:45s} {row['value']} {row['unit']}")
        ss = con.execute("SELECT COUNT(*) c FROM shelter_stats").fetchone()["c"]
        print(f"shelter_stats: {ss}")
        rb = con.execute("SELECT COUNT(*) c FROM rabies_county").fetchone()["c"]
        print(f"rabies_county: {rb}")
    except sqlite3.OperationalError:
        print("\n(no report tables yet - run --reports)")

    print("\nsnapshots:")
    for r in con.execute("SELECT run_at, list_slug, total, fetched FROM snapshots "
                         "ORDER BY run_at DESC LIMIT 10"):
        print(f"  {r['run_at']}  {r['list_slug']:10s} {r['fetched']}/{r['total']}")


def cmd_export(con, outdir="exports"):
    os.makedirs(outdir, exist_ok=True)
    for table in ("animals", "sightings", "snapshots", "stats_images",
                  "shelter_stats", "license_stats", "license_fees",
                  "rabies_county", "source_docs"):
        rows = con.execute(f"SELECT * FROM {table}").fetchall()
        if not rows:
            continue
        path = os.path.join(outdir, f"{table}.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(rows[0].keys())
            for r in rows:
                w.writerow([r[k] for k in r.keys()])
        print(f"wrote {path} ({len(rows)} rows)")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Charlotte-Mecklenburg ACC data harvester")
    ap.add_argument("--init", action="store_true", help="create the database and exit")
    ap.add_argument("--snapshot", action="store_true", help="full pull of all listings")
    ap.add_argument("--no-details", action="store_true", help="skip detail pages")
    ap.add_argument("--detail", metavar="A####", help="fetch one animal's detail page")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--reports", action="store_true",
                    help="pull the published reports (stats index, audit, fees, NCAGR, rabies)")
    ap.add_argument("--ncagr", metavar="XLSX", nargs="?", const=str(NCAGR_LOCAL),
                    help="parse the NCAGR shelter report xlsx (default: local file)")
    ap.add_argument("--ncagr-stats", action="store_true",
                    help="print the Mecklenburg NCAGR species table + facility totals")
    ap.add_argument("--reports-download", action="store_true",
                    help="also download the monthly stats JPGs to ./reports")
    ap.add_argument("--export", metavar="DIR", nargs="?", const="exports",
                    help="dump tables to CSV (default ./exports)")
    ap.add_argument("--lists", default=",".join(LIST_PAGES),
                    help="comma list of: " + ",".join(LIST_PAGES))
    ap.add_argument("--refresh-days", type=int, default=3)
    ap.add_argument("--delay", type=float, default=0.4)
    ap.add_argument("--ocr", action="store_true",
                    help="OCR the downloaded monthly stats JPGs into monthly_stats")
    ap.add_argument("--ocr-force", action="store_true",
                    help="re-OCR images already marked parsed")
    ap.add_argument("--monthly-stats", action="store_true",
                    help="print monthly_stats rows")
    ap.add_argument("--load-monthly", metavar="CSV", nargs="?", const="monthly_2025.csv",
                    help="load hand-read monthly sheet numbers (default monthly_2025.csv)")
    ap.add_argument("--monthly-year", type=int, default=2025)
    ap.add_argument("--db", default=DB_PATH)
    a = ap.parse_args(argv)

    con = connect(a.db)
    if a.init:
        print(f"initialised {a.db}")
        return 0
    if a.detail:
        cmd_detail(con, a.detail, a.delay)
    if a.snapshot:
        slugs = [s.strip() for s in a.lists.split(",") if s.strip()]
        bad = [s for s in slugs if s not in LIST_PAGES]
        if bad:
            ap.error(f"unknown list(s): {bad}")
        cmd_snapshot(con, slugs, with_details=not a.no_details,
                     refresh_days=a.refresh_days, delay=a.delay)
    if a.ncagr:
        cmd_reports_ncagr(con, a.delay, local_path=a.ncagr)
    if a.ncagr_stats:
        cmd_ncagr_stats(con)
    if a.reports:
        cmd_reports(con, a.delay, download=a.reports_download)
    if a.ocr or a.ocr_force:
        cmd_reports_ocr(con, a.delay, force=a.ocr_force)
    if a.load_monthly:
        cmd_load_monthly(con, a.load_monthly, year=a.monthly_year)
    if a.monthly_stats:
        cmd_monthly_stats(con)
    if a.stats:
        cmd_stats(con)
    if a.export:
        cmd_export(con, a.export)
    if not any([a.init, a.detail, a.snapshot, a.stats, a.export, a.reports,
                a.ncagr, a.ncagr_stats]):
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
