"""Interpretable rule-based funding relevance baseline; not a trained model."""
import re

RULE_VERSION = "funding-relevance-rules-v1"


def score_relevance(*, title="", text="", provider="", applicant_types=None,
                    funding_amount=None, deadline=None, page_classification=None):
    """Return a bounded heuristic score, named signals, explanation, and review flag."""
    title, text, provider = (str(value or "") for value in (title, text, provider))
    combined = f"{title}\n{text}".casefold()
    signals = []
    weighted = 0.0
    rules = [
        ("grant_or_fellowship", r"\b(grant|fellowship|award|scholarship)\b", 0.22),
        ("funding_call", r"\b(call for proposals|call for applications|funding call)\b", 0.20),
        ("startup_funding", r"\b(startup|start-up|msme|seed funding|incubat)\b", 0.12),
        ("research_or_innovation", r"\b(research|innovation|r&d|prototype|technology)\b", 0.12),
        ("applicant_or_eligibility", r"\b(eligible|eligibility|applicant|who can apply)\b", 0.10),
    ]
    for name, pattern, weight in rules:
        if re.search(pattern, combined):
            signals.append(name)
            weighted += weight
    if funding_amount or re.search(r"(?:₹|inr|rs\.?\s*)\s?[\d,]+", combined, re.I):
        signals.append("funding_amount_evidence")
        weighted += 0.08
    if deadline or re.search(r"\b(deadline|last date|apply by|closes? on)\b", combined):
        signals.append("deadline_evidence")
        weighted += 0.08
    if applicant_types:
        values = applicant_types if isinstance(applicant_types, (list, tuple, set)) else [applicant_types]
        signals.append("structured_applicant_context")
        weighted += 0.04
    if provider.strip():
        signals.append("provider_context_available")
        weighted += 0.03
    if page_classification in {"individual_opportunity", "programme_page"}:
        signals.append("funding_page_classification_context")
        weighted += 0.05
    score = min(1.0, round(weighted, 3))
    relevance_signal_names = {
        "grant_or_fellowship", "funding_call", "startup_funding",
        "research_or_innovation", "applicant_or_eligibility",
        "funding_amount_evidence", "deadline_evidence",
        "funding_page_classification_context",
    }
    uncertain = (not combined.strip() or 0.30 <= score <= 0.62
                 or not (set(signals) & relevance_signal_names))
    if score >= 0.63:
        band = "higher_rule_signal"
    elif score >= 0.30:
        band = "some_rule_signal"
    else:
        band = "low_rule_signal"
    explanation = ("Matched: " + ", ".join(signals)) if signals else "No configured funding relevance signals matched."
    return {
        "score": score,
        "band": band,
        "signals": signals,
        "explanation": explanation,
        "manual_review_recommended": bool(uncertain),
        "method": "rule_based_baseline",
        "rule_version": RULE_VERSION,
        "trained_model": False,
        "not_proof_of_genuine_funding": True,
    }


