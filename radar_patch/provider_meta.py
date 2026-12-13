
"""Metadata OVERLAY keyed by YOUR existing provider ids. Keep your own registry for URLs.
Rename keys to match your registry. Empty allowed_hosts => only the listing URL's own host."""
import re

META = {
    # Registry-backed aliases and hosts only. No programme mapping is verified in the
    # supplied registry, so rules intentionally remain empty and require manual review.
    "IN-NAT-ANRF": {
        "aliases": ["ANRF", "Anusandhan National Research Foundation"],
        "allowed_hosts": ["anrf.gov.in"],
        "rules": [],
    },
    "IN-NAT-DST": {
        "aliases": ["DST", "Department of Science and Technology"],
        "allowed_hosts": ["dst.gov.in", "www.dst.gov.in"],
        "rules": [],
    },
    "IN-NAT-BIRAC": {
        "aliases": ["BIRAC", "Biotechnology Industry Research Assistance Council"],
        "allowed_hosts": ["birac.nic.in", "www.birac.nic.in"],
        "rules": [],
    },
    "IN-NAT-DBT": {
        "aliases": ["DBT", "Department of Biotechnology"],
"allowed_hosts": [
            "dbtindia.gov.in",
            "dbtepromis.nic.in",
            "www.dbtepromis.nic.in",
            "dbtctep.gov.in",
            "www.dbtctep.gov.in",
            "dbtctep.gov.in",
            "www.dbtctep.gov.in",
        ],
        "rules": [],
    },
    "IN-NAT-ICAR": {
        "aliases": ["ICAR", "Indian Council of Agricultural Research"],
"allowed_hosts": [
            "icar.org.in",
            "www.icar.org.in",
        ],
        "rules": [],
    },
    "IN-NAT-CSIR": {
        "aliases": ["CSIR", "Council of Scientific and Industrial Research"],
        "allowed_hosts": ["csir.res.in", "www.csir.res.in"],
        "rules": [],
    },
    "IN-NAT-MEITY": {
        "aliases": ["MeitY", "Ministry of Electronics and Information Technology"],
        "allowed_hosts": ["meity.gov.in", "www.meity.gov.in"],
        "rules": [],
    },
    "IN-KL-KSUM": {
        "aliases": ["KSUM", "Kerala Startup Mission"],
        # The official KSUM scheme pages link to this application portal.
        # Its pages must still pass independent robots and opportunity checks.
        "allowed_hosts": [
            "startupmission.kerala.gov.in",
            "www.startupmission.kerala.gov.in",
            "grants.startupmission.in",
        ],
        "rules": [],
    },
    "IN-OD-STARTUP-ODISHA": {
        "aliases": ["Startup Odisha"],
"allowed_hosts": [
            "startupodisha.gov.in",
            "www.startupodisha.gov.in",
        ],
        "rules": [],
    },
    "IN-MH-MSINS": {
        "aliases": ["MSINS", "Maharashtra State Innovation Society"],
        "allowed_hosts": ["msins.in"],
        "rules": [],
    },
    "US-NSF": {
        "aliases": ["NSF", "U.S. National Science Foundation"],
        "allowed_hosts": ["www.nsf.gov"],
        "rules": [],
    },
    "US-NIH": {
        "aliases": ["NIH", "U.S. National Institutes of Health", "National Institutes of Health"],
        "allowed_hosts": ["nih.gov", "grants.nih.gov", "grants.gov"],
        "rules": [],
    },
    "UK-UKRI": {
        "aliases": ["UKRI", "UK Research and Innovation"],
        "allowed_hosts": ["ukri.org"],
        "rules": [],
    },
    "EU-EC-RESEARCH": {
        "aliases": ["European Commission Research and Innovation", "European Commission"],
        "allowed_hosts": ["research-and-innovation.ec.europa.eu"],
        "rules": [],
    },
    "JP-JSPS": {
        "aliases": ["JSPS", "Japan Society for the Promotion of Science"],
        "allowed_hosts": ["jsps.go.jp"],
        "rules": [],
    },
    "GB-WELLCOME": {
        "aliases": ["Wellcome"],
        "allowed_hosts": ["wellcome.org"],
        "rules": [],
    },
}


def match_programme(provider, title, text):
    """Return (programme_id|None, reason). Unique match required; ambiguity => None."""
    rules = META.get(provider, {}).get("rules", [])
    blob = f"{title or ''} {(text or '')[:3000]}"
    hits = [pid for pid, rx in rules if re.search(rx, blob, re.I)]
    title_hits = [pid for pid, rx in rules if re.search(rx, title or "", re.I)]

    if len(title_hits) == 1:
        return title_hits[0], "title match"
    if len(set(hits)) == 1:
        return hits[0], "text match"
    if hits:
        return None, "ambiguous: " + ",".join(sorted(set(hits)))
    return None, "no rule matched"


def allowed_hosts_for(provider):
    return tuple(META.get(provider, {}).get("allowed_hosts", ()))


def _has(alias, blob):
    return re.search(
        rf"(?<![a-z0-9]){re.escape(alias.lower())}(?![a-z0-9])",
        blob.lower(),
    ) is not None


def provider_matches(provider, agency, title="", text=""):
    """Strictly verify the extracted agency against configured provider aliases.

    If an agency was extracted, that string must contain a provider alias.
    Page text is consulted only when no agency was extracted, and then only
    the title and first 800 characters of page text are checked.
    """
    if provider not in META:
        return False, "provider_unconfigured"

    aliases = META[provider]["aliases"]

    if agency and agency.strip():
        return (
            (True, "agency_match")
            if any(_has(alias, agency) for alias in aliases)
            else (False, "agency_mismatch")
        )

    head = f"{title or ''} {(text or '')[:800]}"
    return (
        (True, "head_match")
        if any(_has(alias, head) for alias in aliases)
        else (False, "agency_missing_no_head_match")
    )
