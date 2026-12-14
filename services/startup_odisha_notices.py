"""Separate Startup Odisha provider notices from funding opportunities."""
from __future__ import annotations

import hashlib
from datetime import datetime
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

PROVIDER_ID = "IN-OD-STARTUP-ODISHA"
NOTICE_URL = "https://startupodisha.gov.in/startup-notifications/"
REVIEW_REASON = "startup_odisha_notice_requires_manual_review"
ALLOWED_HOST = "startupodisha.gov.in"


def _date_iso(value: str) -> str | None:
    value = " ".join(value.split())
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d",
                "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _safe_attachment(page_url: str, href: str | None) -> str | None:
    if not href:
        return None
    url = urljoin(page_url, href.strip())
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (
        host == ALLOWED_HOST or host.endswith("." + ALLOWED_HOST)
    ):
        return None
    return url


def parse_startup_odisha_notices(html: str, page_url: str = NOTICE_URL) -> list[dict]:
    soup = BeautifulSoup(html or "", "html.parser")
    notices = []

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        header_map = {}

        # The live table has a serial-number column before Title.
        for row in rows:
            cells = row.find_all(["th", "td"], recursive=False)
            labels = [" ".join(cell.stripped_strings).casefold() for cell in cells]
            if any("title" in label for label in labels) and any(
                "start date" in label for label in labels
            ):
                for index, label in enumerate(labels):
                    if "title" in label:
                        header_map["title"] = index
                    elif "start date" in label:
                        header_map["start"] = index
                    elif "end date" in label:
                        header_map["end"] = index
                    elif any(word in label for word in ("download", "attachment", "document")):
                        header_map["attachment"] = index
                break

        for row in rows:
            cells = row.find_all(["th", "td"], recursive=False)
            if not cells or any(cell.name == "th" for cell in cells):
                continue

            values = [" ".join(cell.stripped_strings) for cell in cells]
            if not any(values):
                continue

            # Use labelled columns where available; otherwise use the
            # observed Startup Odisha table layout: Sl No, Title, Start, End, Download.
            title_i = header_map.get("title", 1 if len(cells) >= 5 else 0)
            start_i = header_map.get("start", 2 if len(cells) >= 5 else 1)
            end_i = header_map.get("end", 3 if len(cells) >= 5 else 2)
            attachment_i = header_map.get("attachment", 4 if len(cells) >= 5 else 3)

            if max(title_i, start_i, end_i) >= len(cells):
                continue

            title = values[title_i].strip()
            if not title or title.casefold() in {"title", "sl. no.", "sl no"}:
                continue

            attachment = None
            if attachment_i < len(cells):
                anchor = cells[attachment_i].find("a", href=True)
                if anchor:
                    attachment = _safe_attachment(page_url, anchor.get("href"))

            start_raw = values[start_i] if start_i < len(values) else ""
            end_raw = values[end_i] if end_i < len(values) else ""

            identity = attachment or f"{page_url}|{title.casefold()}"
            key = hashlib.sha256(
                f"{PROVIDER_ID}|{identity}".encode("utf-8")
            ).hexdigest()

            notices.append({
                "notice_key": key,
                "provider_id": PROVIDER_ID,
                "title": title,
                "notice_start_date": _date_iso(start_raw),
                "notice_end_date": _date_iso(end_raw),
                "notice_start_date_raw": start_raw,
                "notice_end_date_raw": end_raw,
                "attachment_url": attachment,
                "source_page_url": page_url,
                "record_type": "provider_notice",
            })

    # A page may contain multiple tables or duplicate rows.
    unique = {}
    for notice in notices:
        unique[notice["notice_key"]] = notice
    return list(unique.values())


def discover_notices(scraper, provider: dict) -> list[dict]:
    """Fetch through the existing scraper so robots, TLS and host checks apply."""
    html, final_url = scraper.fetch(
        NOTICE_URL,
        listing_url=str(provider.get("url") or NOTICE_URL),
        provider_id=PROVIDER_ID,
    )
    return parse_startup_odisha_notices(html, final_url)


def persist_notices(con, notices: list[dict]) -> int:
    """Persist notices separately and queue human review; never create opportunities."""
    con.execute("""
        CREATE TABLE IF NOT EXISTS fr_provider_notice (
            notice_key TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            title TEXT NOT NULL,
            notice_start_date TEXT,
            notice_end_date TEXT,
            notice_start_date_raw TEXT,
            notice_end_date_raw TEXT,
            attachment_url TEXT,
            source_page_url TEXT NOT NULL,
            first_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            review_status TEXT NOT NULL DEFAULT 'pending'
        )
    """)

    for item in notices:
        con.execute("""
            INSERT INTO fr_provider_notice (
                notice_key, provider_id, title,
                notice_start_date, notice_end_date,
                notice_start_date_raw, notice_end_date_raw,
                attachment_url, source_page_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(notice_key) DO UPDATE SET
                title=excluded.title,
                notice_start_date=excluded.notice_start_date,
                notice_end_date=excluded.notice_end_date,
                notice_start_date_raw=excluded.notice_start_date_raw,
                notice_end_date_raw=excluded.notice_end_date_raw,
                attachment_url=excluded.attachment_url,
                source_page_url=excluded.source_page_url,
                last_seen_at=CURRENT_TIMESTAMP
        """, (
            item["notice_key"], item["provider_id"], item["title"],
            item["notice_start_date"], item["notice_end_date"],
            item["notice_start_date_raw"], item["notice_end_date_raw"],
            item["attachment_url"], item["source_page_url"],
        ))

        review_url = item["attachment_url"] or item["source_page_url"]
        con.execute("""
            INSERT INTO fr_review_queue(url, reason, provider)
             VALUES (?, ?, ?)
              ON CONFLICT(url, reason) DO NOTHING
        """, (review_url, REVIEW_REASON, PROVIDER_ID))

    con.commit()
    return len(notices)
