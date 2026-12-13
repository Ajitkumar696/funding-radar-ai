from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import yaml


REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "provider_registry.yaml"
GROUPS = {"india_national", "india_state", "international"}
REQUIRED_FIELDS = {
    "provider_id",
    "provider_name",
    "country",
    "state",
    "provider_type",
    "official_homepage",
    "official_funding_page",
    "discovery_method",
    "supported_funding_types",
    "eligibility_geography",
    "verification_status",
    "last_verified",
    "notes",
}
FUNDING_TYPES = {
    "grants",
    "fellowships",
    "startup_funding",
    "research_collaboration",
    "loans",
    "equity",
}


def test_provider_registry_structure_and_ids():
    registry = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    assert set(registry["groups"]) == GROUPS

    ids = []
    for group in registry["groups"].values():
        assert isinstance(group, list) and group
        for provider in group:
            assert REQUIRED_FIELDS <= provider.keys()
            assert all(provider[field] is not None for field in REQUIRED_FIELDS - {"state", "official_homepage", "official_funding_page", "last_verified"})
            ids.append(provider["provider_id"])
            assert provider["verification_status"] in {"verified", "pending_verification"}
            assert isinstance(provider["supported_funding_types"], list)
            assert set(provider["supported_funding_types"]) <= FUNDING_TYPES

            for field in ("official_homepage", "official_funding_page"):
                url = provider[field]
                if url is not None:
                    parsed = urlparse(url)
                    assert parsed.scheme == "https" and parsed.netloc

            if provider["verification_status"] == "verified":
                assert provider["official_homepage"] and provider["official_funding_page"]
                assert date.fromisoformat(provider["last_verified"]).isoformat() == provider["last_verified"]
            else:
                assert provider["last_verified"] is None

    assert len(ids) == len(set(ids))
