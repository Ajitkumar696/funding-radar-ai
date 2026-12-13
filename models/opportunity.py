"""Validated, dependency-free models for funding data."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Optional


class FundingInstrument(StrEnum):
    GRANT = "grant"
    FELLOWSHIP = "fellowship"
    SOFT_LOAN = "soft_loan"
    EQUITY = "equity"
    IN_KIND = "in_kind"


class VerificationStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    REJECTED = "rejected"


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class FundingScheme:
    name: str
    agency: str
    instrument_type: FundingInstrument
    id: Optional[int] = None
    official_url: Optional[str] = None
    description: Optional[str] = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verified_at: Optional[str] = None


@dataclass(frozen=True)
class FundingSchemeSource:
    """Provenance for one imported or reviewed source record."""

    scheme_id: int
    source_document: str
    source_page: Optional[str] = None
    source_reference: Optional[str] = None
    historical_verification_status: Optional[str] = None
    import_verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verified_at: Optional[str] = None


@dataclass(frozen=True)
class Opportunity:
    title: str
    official_source_url: str
    id: Optional[int] = None
    scheme_id: Optional[int] = None
    source_agency: Optional[str] = None
    summary: Optional[str] = None
    announced_date: Optional[str] = None
    deadline: Optional[str] = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verified_at: Optional[str] = None


@dataclass(frozen=True)
class ApplicantProfile:
    name: str
    applicant_type: str
    id: Optional[int] = None
    organization_name: Optional[str] = None
    stage: Optional[str] = None
    trl: Optional[int] = None
    state: Optional[str] = None
    dpiit_status: Optional[bool] = None
    previous_funding: Optional[bool] = None
    previous_funding_details: Optional[str] = None


@dataclass(frozen=True)
class EligibilityRule:
    opportunity_id: int
    rule_type: str
    condition: str
    condition_status: str = "unknown"
    evidence_text: Optional[str] = None
    evidence_url: Optional[str] = None
    id: Optional[int] = None

