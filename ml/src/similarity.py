"""Non-destructive TF-IDF similarity checks for possible duplicate pages."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


def normalize_text(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold()).strip()


def canonical_url(url):
    parts = urlsplit(str(url or "").strip())
    if not parts.scheme or not parts.netloc:
        return str(url or "").strip().casefold()
    query = sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                   if key.casefold() not in {"utm_source", "utm_medium", "utm_campaign", "fbclid", "gclid"})
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/") or "/",
                       urlencode(query, doseq=True), ""))


def _record_text(row):
    return " ".join(str(row.get(key) or "") for key in ("title", "description", "text"))


def compare_records(records, *, possible_threshold=0.72, strong_threshold=0.90):
    """Return candidate pairs only; this function never merges or writes records."""
    if not 0.0 <= possible_threshold <= strong_threshold <= 1.0:
        raise ValueError("Thresholds must satisfy 0 <= possible <= strong <= 1")
    items = list(records)
    if not items:
        return []
    if len(items) < 2:
        return []
    texts = [_record_text(item) for item in items]
    normalized = [normalize_text(text) for text in texts]
    if not any(normalized):
        return []
    vector_texts = [text if normalize_text(text) else f"empty_document_{index}"
                    for index, text in enumerate(texts)]
    vectors = TfidfVectorizer(ngram_range=(1, 2), min_df=1).fit_transform(vector_texts)
    scores = cosine_similarity(vectors)
    pairs = []
    for left in range(len(items)):
        for right in range(left + 1, len(items)):
            a, b = items[left], items[right]
            same_url = bool(a.get("source_url") and b.get("source_url") and
                            canonical_url(a["source_url"]) == canonical_url(b["source_url"]))
            same_text = bool(normalized[left] and normalized[left] == normalized[right])
            score = 1.0 if same_url or same_text else float(scores[left, right])
            shared_identity = bool(a.get("canonical_opportunity_identity") and
                                   a.get("canonical_opportunity_identity") == b.get("canonical_opportunity_identity"))
            if shared_identity:
                kind, reason = "same_canonical_identity", "Existing canonical opportunity identity matches."
            elif same_url or same_text:
                kind, reason = "exact_duplicate", "Canonical source URL or normalized page text matches."
            elif score >= possible_threshold:
                kind = "possible_duplicate" if score < strong_threshold else "strong_text_similarity"
                reason = "TF-IDF text similarity is high; this does not prove it is the same funding call."
            else:
                continue
            page_kinds = {a.get("record_classification"), b.get("record_classification")}
            if page_kinds & {"programme_page", "listing_page", "homepage"} and kind not in {"same_canonical_identity", "exact_duplicate"}:
                kind = "related_context_review"
                reason += " A programme/listing/homepage may describe several distinct calls."
            pairs.append({
                "left_id": a.get("record_id", a.get("id", left)),
                "right_id": b.get("record_id", b.get("id", right)),
                "similarity": round(score, 4),
                "match_type": kind,
                "explanation": reason,
                "requires_human_review": kind != "exact_duplicate" and kind != "same_canonical_identity",
                "automatic_merge": False,
            })
    return pairs




