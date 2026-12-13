"""Phase 3: cautious, evidence-validated extraction from official call pages."""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

import requests

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "openai/gpt-oss-20b"
CALL_MARKERS = ("call for proposal", "call for applications", "call for expression",
                "applications are invited", "invited to apply", "submit proposal",
                "proposal submission", "open call", "last date", "deadline",
                "applications invited", "invitation for research pre-proposals",
                "invites research project proposals", "invites proposals for funding",
                "pre-proposals for funding")


MONEY_VALUE_RE = re.compile(
    r"(?:Rs\.?|INR|USD|GBP|EUR|JPY|\u20b9|\u00a3|\u20ac|\u00a5|\$)\s*\d[\d,]*(?:\.\d+)?"
    r"|\d[\d,]*(?:\.\d+)?\s*(?:thousand|million|billion|lakhs?|crores?|USD|GBP|EUR|INR|JPY)",
    re.IGNORECASE,
)


def _is_supported_money_value(value: str, evidence: str) -> bool:
    """Require a monetary figure whose numeric value appears in its evidence."""
    if not MONEY_VALUE_RE.search(value or ""):
        return False
    if not MONEY_VALUE_RE.search(evidence or ""):
        return False

    value_numbers = [
        number.replace(",", "")
        for number in re.findall(r"\d[\d,]*(?:\.\d+)?", value)
    ]
    evidence_numbers = {
        number.replace(",", "")
        for number in re.findall(r"\d[\d,]*(?:\.\d+)?", evidence)
    }
    return bool(value_numbers) and all(
        number in evidence_numbers for number in value_numbers
    )


class NotOpportunityError(ValueError):
    """Candidate lacks evidence that it is an individual funding call."""


@dataclass
class ExtractionResult:
    records: list[dict[str, Any]]
    errors: list[str]
    skipped: list[dict[str, str]] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)


class GroqExtractor:
    def __init__(self, api_key: str | None = None, model: str | None = None,
                 timeout: int = 90, session=None, max_retries: int = 3,
                 backoff_factor: float = 1.0, max_backoff: float = 30.0,
                 sleep=time.sleep):
        self.api_key = api_key or os.getenv("GROQ_API_KEY")
        self.model = model or os.getenv("GROQ_MODEL") or DEFAULT_MODEL
        self.timeout = timeout
        self.session = session or requests.Session()
        self.max_retries = max(0, int(max_retries))
        self.backoff_factor = max(0.0, float(backoff_factor))
        self.max_backoff = max(0.0, float(max_backoff))
        self.sleep = sleep
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.usage_metadata_available = False
        self.request_count = 0

    @staticmethod
    def _looks_like_call(candidate: dict[str, Any]) -> bool:
        url = str(candidate.get("official_source_url") or "")
        path = urlparse(url).path.strip("/")
        if not path:
            return False
        source = " ".join(str(candidate.get(key) or "") for key in
                          ("title", "summary", "source_text", "evidence")).lower()
        return any(marker in source for marker in CALL_MARKERS)

    @staticmethod
    def _schema() -> dict[str, Any]:
        nullable_string = {"anyOf": [{"type": "string"}, {"type": "null"}]}
        props = {
            "is_opportunity": {"type": "boolean"},
            "title": {"type": "string"},
            "agency": {"type": "string"},
            "official_source_url": {"type": "string"},
            "summary": nullable_string,
            "announced_date": nullable_string,
            "deadline": nullable_string,
            "eligibility": nullable_string,
            "funding_amount": nullable_string,
            "status": {"type": "string", "enum": ["open", "closed", "withdrawn", "unknown"]},
            "title_evidence": nullable_string,
            "summary_evidence": nullable_string,
            "announced_date_evidence": nullable_string,
            "deadline_evidence": nullable_string,
            "eligibility_evidence": nullable_string,
            "funding_amount_evidence": nullable_string,
            "status_evidence": nullable_string,
        }
        return {"type": "object", "properties": props, "required": list(props),
                "additionalProperties": False}

    @staticmethod
    def _retry_after(response) -> float | None:
        raw = response.headers.get("Retry-After") if getattr(response, "headers", None) else None
        if not raw:
            return None
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            try:
                when = parsedate_to_datetime(raw)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                return None

    def _post(self, payload: dict[str, Any]):
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": "FundingRadarAI/1.0",
        }
        for attempt in range(self.max_retries + 1):
            self.request_count += 1
            try:
                response = self.session.post(GROQ_URL, headers=headers, json=payload, timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt >= self.max_retries:
                    raise RuntimeError(f"Groq network error after {attempt + 1} attempt(s): {exc}") from exc
                self.sleep(min(self.max_backoff, self.backoff_factor * (2 ** attempt)))
                continue
            if response.status_code in {408, 429} or 500 <= response.status_code <= 599:
                if attempt >= self.max_retries:
                    raise RuntimeError(self._http_error(response, attempts=attempt + 1))
                delay = self._retry_after(response)
                if delay is None:
                    delay = min(self.max_backoff, self.backoff_factor * (2 ** attempt))
                self.sleep(delay)
                continue
            self._record_usage(response)
            if not response.ok:
                # A 400 is permanent for this payload; retain Groq's structured body for diagnosis.
                raise RuntimeError(self._http_error(response))
            return response
        raise AssertionError("retry loop exhausted")

    def _record_usage(self, response) -> None:
        try:
            usage = response.json().get("usage")
        except (ValueError, TypeError, AttributeError):
            usage = None
        if not isinstance(usage, dict) or not any(key in usage for key in self.usage):
            return
        self.usage_metadata_available = True
        for key in self.usage:
            value = usage.get(key)
            if value is not None:
                self.usage[key] += int(value)

    @staticmethod
    def _parse_json_content(content: Any) -> dict[str, Any]:
        if not isinstance(content, str):
            raise ValueError("Groq response content must be a JSON string")
        cleaned = content.strip()
        fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", cleaned, re.I | re.S)
        if fence:
            cleaned = fence.group(1).strip()
        try:
            value = json.loads(cleaned)
        except json.JSONDecodeError:
            start = cleaned.find("{")
            if start < 0:
                raise ValueError(f"Groq returned malformed JSON: {cleaned[:500]}")
            try:
                value, _ = json.JSONDecoder().raw_decode(cleaned[start:])
            except json.JSONDecodeError as exc:
                raise ValueError(f"Groq returned malformed JSON: {cleaned[:500]}") from exc
        if not isinstance(value, dict):
            raise ValueError("Groq response JSON must be an object")
        return value

    def complete_adapter_json(self, prompt: str):
        """Complete one V2.2 prompt through the existing configured Groq client.

        Returns raw model text plus response usage metadata for the adapter's
        evidence validator and per-attempt usage ledger.
        """
        if not self.api_key:
            raise RuntimeError("GROQ_API_KEY is not set")
        response = self._post({
            "model": self.model,
            "temperature": 0,
            "max_completion_tokens": 4096,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "Return only the requested JSON object. Do not infer facts."},
                {"role": "user", "content": prompt},
            ],
        })
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"Groq response missing choices[0].message.content: {response.text[:500]}") from exc
        return content, (response.json().get("usage") or {})

    @staticmethod
    def _http_error(response, attempts: int | None = None) -> str:
        try:
            detail = json.dumps(response.json(), ensure_ascii=False)
        except (ValueError, AttributeError):
            detail = getattr(response, "text", "")[:2000]
        suffix = f" after {attempts} attempt(s)" if attempts else ""
        return f"Groq HTTP {response.status_code}{suffix}: {detail[:2000]}"

    def extract(self, candidate: dict[str, Any]) -> dict[str, Any]:
        classification = candidate.get("record_classification")
        if classification and classification != "individual_opportunity":
            raise NotOpportunityError(f"Skipped page classification: {classification}")
        if not self.api_key:
            raise RuntimeError("GROQ_API_KEY is not set")
        if not self._looks_like_call(candidate):
            raise NotOpportunityError("Skipped: no individual funding-call evidence in candidate text")
        prompt = {
            "task": "Extract an individual funding call only when the supplied official page proves it is one.",
            "rules": [
                "Return one JSON object with is_opportunity, title, agency, official_source_url, summary, announced_date, deadline, eligibility, funding_amount, status, and evidence fields.",
                "Return JSON matching the schema. Use null for unavailable summary, dates, or evidence.",
                "Do not infer a call is open because a page is reachable or a program is called active.",
                "Dates must be ISO YYYY-MM-DD only if unambiguous; preserve unknown dates as null.",
                "Status must be open, closed, withdrawn, or unknown, based on explicit page text.",
                "Every non-null title, summary, date, or non-unknown status needs a short verbatim quote from source_text in its corresponding evidence field.",
                "Every non-null eligibility and funding_amount needs a short verbatim quote in its corresponding evidence field.",
                "funding_amount must be a numeric monetary amount or range with currency or scale; never put descriptive prose in this field.",
                "Return the amount or range awarded per applicant/project, not the total programme budget. If only the overall call budget is stated, use null.",
                "Use null for eligibility or funding_amount when the page does not state it.",
                "Do not classify homepages, categories, directories, profiles, news, publications, guidance pages, or generic programme descriptions as opportunities.",
            ],
            "source": candidate,
        }
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_completion_tokens": 4096,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": "Extract facts carefully. Return only schema compliant JSON."},
                         {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}],
        }
        response = self._post(payload)
        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"Groq response missing choices[0].message.content: {response.text[:500]}") from exc
        data = self._parse_json_content(content)
        return self.validate(data, candidate)

    @classmethod
    def validate(cls, data: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("Extraction must be a JSON object")
        if data.get("is_opportunity") is not True:
            raise NotOpportunityError("Source is not supported as a specific funding opportunity")
        title = str(data.get("title") or "").strip()
        url = str(candidate.get("official_source_url") or "").strip()
        if not title:
            raise ValueError("Missing opportunity title")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Invalid official source URL")
        returned_url = str(data.get("official_source_url") or url)
        if returned_url != url:
            raise ValueError("Extraction may not replace the discovered official source URL")
        if urlparse(returned_url).netloc.lower() != parsed.netloc.lower():
            raise ValueError("Extracted URL host differs from the official source host")
        source = re.sub(r"\s+", " ", str(candidate.get("source_text") or "")).strip().casefold()

        expected_agency = str(candidate.get("source_agency") or candidate.get("agency") or "").strip()
        extracted_agency = str(data.get("agency") or expected_agency).strip()
        normalize_agency = lambda value: re.sub(r"[^a-z0-9]+", "", value.casefold())
        if expected_agency and normalize_agency(extracted_agency) != normalize_agency(expected_agency):
            raise ValueError("Extracted agency does not match the configured provider")

        def supported(field: str, evidence_field: str, required: bool = False) -> str | None:
            value = data.get(field)
            if value is None:
                return None
            value = str(value).strip()
            evidence = str(data.get(evidence_field) or "").strip()
            if not evidence:
                if required:
                    raise ValueError(f"{field} has no supporting {evidence_field}")
                return None
            normalized_quote = re.sub(r"\s+", " ", evidence).strip().casefold()
            if not source or normalized_quote not in source:
                if required:
                    raise ValueError(f"{evidence_field} is not quoted from source_text")
                return None
            return value

        supported("title", "title_evidence", required=True)
        title_evidence = str(data.get("title_evidence") or "").strip()
        title_tokens = {word for word in re.findall(r"[\w]+", title.casefold()) if len(word) > 2}
        quote_tokens = set(re.findall(r"[\w]+", title_evidence.casefold()))
        if title_tokens and not title_tokens.issubset(quote_tokens):
            raise ValueError("title_evidence does not substantiate the extracted title")
        summary = supported("summary", "summary_evidence")
        eligibility = supported("eligibility", "eligibility_evidence")
        funding_amount = supported("funding_amount", "funding_amount_evidence")
        funding_evidence = str(data.get("funding_amount_evidence") or "").strip()
        if funding_amount and not _is_supported_money_value(funding_amount, funding_evidence):
            funding_amount = None
        dates: dict[str, str | None] = {}
        for field in ("announced_date", "deadline"):
            value = data.get(field)
            if value is None:
                dates[field] = None
                continue
            try:
                dates[field] = date.fromisoformat(str(value)).isoformat()
            except ValueError as exc:
                raise ValueError(f"{field} must be ISO YYYY-MM-DD or null") from exc
            if supported(field, f"{field}_evidence") is None:
                dates[field] = None
        date_evidence = "; ".join(dict.fromkeys(
            str(data.get(f"{field}_evidence") or "").strip()
            for field in ("announced_date", "deadline")
            if dates[field] is not None and data.get(f"{field}_evidence")
        )) or None
        if not any(dates.values()):
            date_evidence = None
        status = data.get("status", "unknown")
        if status not in {"open", "closed", "withdrawn", "unknown"}:
            raise ValueError("Invalid status")
        status_evidence = data.get("status_evidence")
        if status != "unknown":
            if supported("status", "status_evidence") is None:
                status = "unknown"
                status_evidence = None
        else:
            status_evidence = None
        return {"title": title, "source_agency": expected_agency or extracted_agency,
                "official_source_url": url, "summary": summary,
                "eligibility": eligibility, "eligibility_evidence": data.get("eligibility_evidence") if eligibility else None,
                "funding_amount": funding_amount,
                "funding_amount_evidence": data.get("funding_amount_evidence") if funding_amount else None,
                "provider_evidence_url": url,
                "announced_date": dates["announced_date"], "deadline": dates["deadline"],
                "status": status, "title_evidence": title_evidence,
                "summary_evidence": data.get("summary_evidence") if summary is not None else None,
                "date_evidence": date_evidence, "status_evidence": status_evidence}

    def extract_many(self, candidates: list[dict[str, Any]]) -> ExtractionResult:
        records: list[dict[str, Any]] = []
        errors: list[str] = []
        skipped: list[dict[str, str]] = []
        failed: list[dict[str, Any]] = []
        for index, candidate in enumerate(candidates):
            url = str(candidate.get("official_source_url", ""))
            try:
                records.append(self.extract(candidate))
            except NotOpportunityError as exc:
                skipped.append({"official_source_url": url, "reason": str(exc)})
            except Exception as exc:
                detail = f"candidate[{index}] {url}: {type(exc).__name__}: {exc}"
                errors.append(detail)
                failed.append({"candidate": candidate, "error": detail})
        return ExtractionResult(records, errors, skipped, failed)
