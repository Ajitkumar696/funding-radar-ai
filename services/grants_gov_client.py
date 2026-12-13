
"""Read-only NIH opportunity discovery through the official Grants.gov API."""
from __future__ import annotations

from datetime import datetime
from html.parser import HTMLParser
from typing import Any

import requests


SEARCH_URL = "https://api.grants.gov/v1/api/search2"
DETAIL_URL = "https://api.grants.gov/v1/api/fetchOpportunity"
AGENCY_CODE = "HHS-NIH11"
OFFICIAL_DETAIL_PAGE = "https://www.grants.gov/search-results-detail"

DEFAULT_TIMEOUT = (10, 30)


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        value = " ".join(data.split())
        if value:
            self.parts.append(value)


def plain_text(value: Any) -> str:
    """Convert API synopsis HTML into readable text without external dependencies."""
    if not isinstance(value, str):
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
    except Exception:
        return " ".join(value.split())
    return " ".join(parser.parts)


def _check_response(response: requests.Response) -> dict[str, Any]:
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Grants.gov returned a non-object JSON response")
    if payload.get("errorcode") not in (None, 0, "0"):
        raise RuntimeError(
            f"Grants.gov API error {payload.get('errorcode')}: "
            f"{payload.get('msg') or payload.get('message') or 'unspecified error'}"
        )
    return payload


def _data(payload: dict[str, Any]) -> dict[str, Any]:
    value = payload.get("data", payload)
    if not isinstance(value, dict):
        raise ValueError("Grants.gov response has no valid data object")
    return value


def _parse_date(value: Any) -> str | None:
    """Return a date-only ISO value; do not shift US dates into another timezone."""
    if not isinstance(value, str) or not value.strip():
        return None

    raw = value.strip()
    for fmt in (
        "%m/%d/%Y",
        "%b %d, %Y %I:%M:%S %p EST",
        "%b %d, %Y %I:%M:%S %p EDT",
        "%b %d, %Y",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


class GrantsGovClient:
    """Small injectable client; tests can supply a requests-compatible session."""

    def __init__(self, session=None, timeout=DEFAULT_TIMEOUT):
        self.session = session or requests.Session()
        self.timeout = timeout

    def search_nih(self, limit: int = 10) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        body = {
            "keyword": "",
            "oppNum": "",
            "agencies": AGENCY_CODE,
            "sortBy": "openDate|desc",
            "rows": limit,
            "startRecordNum": 0,
            "oppStatuses": "posted|forecasted",
        }
        response = self.session.post(
            SEARCH_URL, json=body, timeout=self.timeout
        )
        data = _data(_check_response(response))

        hits = data.get("oppHits") or data.get("opportunities") or []
        if not isinstance(hits, list):
            raise ValueError("Grants.gov search response has no opportunity list")

        # Enforce the NIH agency filter locally as well as in the API request.
        return [
            item for item in hits
            if isinstance(item, dict)
            and str(item.get("agencyCode") or "").strip().upper() == AGENCY_CODE
        ]

    def fetch_opportunity(self, opportunity_id: Any) -> dict[str, Any]:
        if not str(opportunity_id).isdigit():
            raise ValueError("Invalid Grants.gov opportunity ID")

        response = self.session.post(
            DETAIL_URL,
            json={"opportunityId": int(opportunity_id)},
            timeout=self.timeout,
        )
        data = _data(_check_response(response))
        return data

    def get_nih_opportunities(self, limit: int = 10) -> list[dict[str, Any]]:
        records = []
        for hit in self.search_nih(limit=limit):
            opportunity_id = hit.get("id") or hit.get("opportunityId")
            if opportunity_id is None:
                continue

            detail = self.fetch_opportunity(opportunity_id)
            agency = detail.get("agencyDetails") or {}
            if not isinstance(agency, dict):
                agency = {}

            agency_code = str(
                detail.get("owningAgencyCode")
                or hit.get("agencyCode")
                or ""
            ).strip().upper()
            if agency_code != AGENCY_CODE:
                continue

            title = str(
                detail.get("opportunityTitle")
                or hit.get("title")
                or ""
            ).strip()
            if not title:
                continue

            synopsis_value = detail.get("synopsis")
            if isinstance(synopsis_value, dict):
                synopsis_value = (
                    synopsis_value.get("synopsisDesc")
                    or synopsis_value.get("description")
                    or ""
                )
            synopsis = plain_text(
                synopsis_value or detail.get("synopsisDesc") or ""
            )
            number = str(
                detail.get("opportunityNumber")
                or hit.get("number")
                or ""
            ).strip()
            status = str(
                hit.get("oppStatus")
                or hit.get("opportunityStatus")
                or ""
            ).strip().casefold()

            deadline = (
                _parse_date(hit.get("closeDate"))
                or _parse_date(detail.get("originalDueDate"))
            )

            records.append({
                "opportunity_id": str(opportunity_id),
                "opportunity_number": number,
                "title": title,
                "agency": str(
                    agency.get("agencyName") or "National Institutes of Health"
                ),
                "agency_code": agency_code,
                "api_status": status,
                "deadline": deadline,
                "summary": synopsis,
                "detail_url": f"{OFFICIAL_DETAIL_PAGE}/{opportunity_id}",
            })

        return records
