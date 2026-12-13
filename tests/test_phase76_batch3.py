from services import live_collection
from services.registry_discovery import classify_page, registered_providers


def test_batch3_targets_only_six_international_providers():
    providers = [p for p in registered_providers() if p["batch"] == "international"]
    assert [p["provider_id"] for p in providers] == [
        "US-NSF", "US-NIH", "UK-UKRI", "EU-EC-RESEARCH", "JP-JSPS", "GB-WELLCOME"
    ]


def test_batch3_runner_enforces_page_and_extraction_caps_without_retries(monkeypatch, tmp_path):
    captured = {}

    def fake_run(batch, prefix, db_path, **kwargs):
        captured.update(batch=batch, prefix=prefix, db_path=db_path, **kwargs)
        return {"batch": batch}

    monkeypatch.setattr(live_collection, "_run_batch", fake_run)
    path = tmp_path / "offline.sqlite3"
    assert live_collection.run_batch3(path) == {"batch": "international"}
    assert captured == {
        "batch": "international", "prefix": "phase76_batch3", "db_path": path,
        "max_pages_per_provider": 3, "max_extractions": 5,
        "rate_limit_seconds": 1.0, "groq_max_retries": 0,
    }


def test_batch3_classification_rejects_generic_nsf_guidance_pages():
    assert classify_page("US-NSF", "https://www.nsf.gov/funding/getting-started",
                         "Getting Started", "NSF describes how funding opportunities work") == "guidance_page"
    assert classify_page("US-NSF", "https://www.nsf.gov/funding/submitting-proposal",
                         "Submitting Your Proposal", "How to submit a proposal") == "guidance_page"
