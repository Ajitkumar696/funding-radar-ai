"""Genuine offline test of run_pipeline() and its real production orchestration."""
from __future__ import annotations

import json
from pathlib import Path

import requests
import yaml

import main
from services.groq_extractor import GroqExtractor as RealGroqExtractor
from services.registry_discovery import registered_providers
from storage.database import connect
from notifications.telegram_notifier import TelegramNotifier


BASE_BIG = ("BIRAC invites applications for the BIG grant call. Call for proposals. "
            "Applications are invited. Deadline: 31 January 2027. Grant up to Rs 50 lakh. "
            "Eligibility: DPIIT-recognised startups.")
BASE_SEED = ("BIRAC invites applications for the SEED grant call. Call for proposals. "
             "Applications are invited. Deadline: 31 March 2027. Grant up to Rs 20 lakh. "
             "Eligibility: DPIIT-recognised startups.")
BASE_REVIEW = ("BIRAC invites applications for the BIRAC grant call lacking provider corroboration. "
               "Call for proposals. Applications are invited. Deadline: 30 April 2027. "
               "Grant up to Rs 10 lakh. Eligibility: DPIIT-recognised startups.")
BIG_APPLY = "https://birac.nic.in/apply/big"
BIG_APPLY_NEW = "https://birac.nic.in/apply/big-revised"
SEED_APPLY = "https://birac.nic.in/apply/seed"
REVIEW_APPLY = "https://birac.nic.in/apply/review"


def _payload(kind: str, *, changed: bool = False) -> dict:
    if kind == "big":
        title, agency = "BIG grant call", "BIRAC"
        deadline = "28 February 2027" if changed else "31 January 2027"
        amount = "Grant up to Rs 65 lakh" if changed else "Grant up to Rs 50 lakh"
        app = BIG_APPLY_NEW if changed else BIG_APPLY
    elif kind == "seed":
        title, agency, deadline, amount, app = (
            "SEED grant call", "BIRAC", "31 March 2027", "Grant up to Rs 20 lakh", SEED_APPLY)
    else:
        title, agency, deadline, amount, app = (
            "BIRAC grant call lacking provider corroboration", "Unrelated Institute",
            "30 April 2027", "Grant up to Rs 10 lakh", REVIEW_APPLY)
    source = {"big": BASE_BIG, "seed": BASE_SEED, "review": BASE_REVIEW}[kind]
    if kind == "big" and changed:
        source = ("BIRAC invites applications for the BIG grant call. Call for proposals. "
                  "Applications are invited. Deadline extended to 28 February 2027. "
                  "Revised grant up to Rs 65 lakh. Eligibility: DPIIT-recognised startups.")
    if changed and kind == "big":
        title_quote = "BIRAC invites applications for the BIG grant call"
        deadline_quote = "28 February 2027"
        amount_quote = "Revised grant up to Rs 65 lakh"
    else:
        title_quote = source.split(". Call for proposals")[0]
        deadline_quote = deadline
        amount_quote = amount
    app_quote = f"Application link: Apply now {app}"
    return {
        "title": title, "agency": agency, "deadline": deadline, "open_date": None,
        "amount_text": amount.replace("Grant ", ""), "eligibility": "DPIIT-recognised startups",
        "application_url": app, "research_area": None, "instrument": "grant",
        "quotes": {"title": title_quote, "deadline": deadline_quote,
                   "amount_text": amount_quote, "eligibility": "DPIIT-recognised startups",
                   "application_url": app_quote},
    }


class _Response:
    status_code = 200
    headers = {"Content-Type": "text/html"}

    def __init__(self, text: str, url: str):
        self.text, self.url = text, url

    def raise_for_status(self):
        return None


class _FixtureHTTP:
    """In-memory provider routes; robots are allowed by this offline gate fixture."""
    def __init__(self, routes, **_kwargs):
        self.routes = routes
        self.headers = {}

    def check(self, _url):
        return "allow"

    def get(self, url, **_kwargs):
        if "csir.res.in" in url:
            raise requests.ConnectionError("fixture provider outage")
        if url not in self.routes:
            raise AssertionError(f"Unexpected offline HTTP URL: {url}")
        return _Response(self.routes[url], url)


class _MockGroq(RealGroqExtractor):
    """Keep the actual adapter interface, replacing only the external completion."""
    run_number = 1

    def __init__(self, *args, **kwargs):
        self.timeout = kwargs.get("timeout", 90)
        self.max_retries = kwargs.get("max_retries", 0)
        self.model = "mock-groq"
        self.request_count = 0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.usage_metadata_available = False

    def complete_adapter_json(self, prompt: str):
        self.request_count += 1
        if "SEED grant call" in prompt and self.run_number == 2:
            raise RuntimeError("fixture Groq extraction outage")
        kind = "big" if "BIG grant call" in prompt else "seed" if "SEED grant call" in prompt else "review"
        changed = kind == "big" and self.run_number >= 2
        return json.dumps(_payload(kind, changed=changed))


class _TelegramTransport:
    def __init__(self):
        self.messages = []
        self.uncertain_sent = False

    class _TelegramResponse:
        def __init__(self, message_id):
            self.message_id = message_id

        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"message_id": self.message_id}}

    def post(self, _url, *, data, timeout):
        self.messages.append(data["text"])
        if "SEED grant call" in data["text"] and not self.uncertain_sent:
            self.uncertain_sent = True
            raise requests.Timeout("fixture response lost after request")
        return self._TelegramResponse(len(self.messages) + 100)


def _detail(title: str, body: str, application_url: str) -> str:
    return (f"<html><h1>{title}</h1><main><p>{body}</p>"
            f'<a href="{application_url}">Apply now</a></main></html>')


def test_run_pipeline_real_offline_end_to_end(tmp_path, monkeypatch):
    db_path = tmp_path / "offline.sqlite3"
    state_dir = tmp_path / "runs"
    registry_path = tmp_path / "provider_registry.yaml"
    registry_path.write_text(yaml.safe_dump({"groups": {"fixture": [
        {"provider_id": "IN-NAT-BIRAC", "provider_name": "Biotechnology Industry Research Assistance Council",
         "verification_status": "verified", "official_homepage": "https://birac.nic.in/",
         "official_funding_page": "https://birac.nic.in/cfp.php",
         "supported_funding_types": ["grants"]},
        {"provider_id": "IN-NAT-CSIR", "provider_name": "Council of Scientific and Industrial Research",
         "verification_status": "verified", "official_homepage": "https://csir.res.in/",
         "official_funding_page": "https://csir.res.in/en/news-call-for-proposals-announcements?page=1",
         "supported_funding_types": ["grants"]},
    ]}}), encoding="utf-8")

    big_url = "https://birac.nic.in/web/desc_new.php?call=big"
    seed_url = "https://birac.nic.in/web/desc_new.php?call=seed"
    review_url = "https://birac.nic.in/web/desc_new.php?call=review"
    listing = "https://birac.nic.in/cfp.php"
    routes = {
        listing: (f'<a href="{big_url}">BIG grant call</a>'
                  f'<a href="{seed_url}">SEED grant call</a>'
                  f'<a href="{review_url}">BIRAC grant call</a>'),
        big_url: _detail("BIG grant call", BASE_BIG, BIG_APPLY),
        seed_url: _detail("SEED grant call", BASE_SEED, SEED_APPLY),
        review_url: _detail("BIRAC grant call lacking provider corroboration", BASE_REVIEW, REVIEW_APPLY),
    }

    transport = _TelegramTransport()
    # This end-to-end case verifies a confirmed digest send; uncertain delivery
    # and quarantine are exercised independently in test_daily_digest.py.
    transport.uncertain_sent = True
    monkeypatch.setattr(main, "registered_providers",
                        lambda: registered_providers(registry_path))
    monkeypatch.setattr(main, "RobotsRateLimitedSession",
                        lambda **kwargs: _FixtureHTTP(routes, **kwargs))
    monkeypatch.setattr(main, "GroqExtractor", _MockGroq)
    monkeypatch.setattr(main, "TelegramNotifier",
                        lambda db_path: TelegramNotifier(token="offline", chat_id="offline",
                                                         db_path=db_path, session=transport))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "offline")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "offline")
    monkeypatch.setenv("GROQ_API_KEY", "offline-mock")
    monkeypatch.delenv("FUNDING_RADAR_ML_SHADOW", raising=False)
    monkeypatch.setenv("FUNDING_RADAR_GROQ_MAX_RETRIES", "0")

    results = []
    for run_number in (1, 2, 3):
        _MockGroq.run_number = run_number
        if run_number >= 2:
            routes[big_url] = _detail(
                "BIG grant call",
                "BIRAC invites applications for the BIG grant call. Call for proposals. "
                "Applications are invited. Deadline extended to 28 February 2027. "
                "Revised grant up to Rs 65 lakh. Eligibility: DPIIT-recognised startups.",
                BIG_APPLY_NEW,
            )
        results.append(main.run_pipeline(db_path=db_path, state_dir=state_dir,
                                         max_pages_per_provider=5, max_groq_calls=10))
        if run_number == 2:
            # The injected Groq failure happens for the existing SEED call on
            # this pass; its previously stored facts/evidence must survive it.
            with connect(db_path) as con:
                seed_row = con.execute(
                    "SELECT title,verification_status,deadline FROM opportunities "
                    "WHERE official_source_url=?",
                    ("https://birac.nic.in/web/desc_new.php?call=seed",),
                ).fetchone()
                seed_amount = con.execute(
                    "SELECT funding_amount FROM opportunity_registry_metadata "
                    "WHERE opportunity_id=(SELECT id FROM opportunities WHERE official_source_url=?)",
                    ("https://birac.nic.in/web/desc_new.php?call=seed",),
                ).fetchone()[0]
                seed_evidence = con.execute(
                    "SELECT value FROM fr_evidence WHERE opportunity_key=? AND field='amount_text'",
                    ("https://birac.nic.in/web/desc_new.php?call=seed",),
                ).fetchone()[0]
            assert tuple(seed_row) == ("SEED grant call", "verified", "2027-03-31")
            assert seed_amount == "up to Rs 20 lakh"
            assert seed_evidence == "up to Rs 20 lakh"

    # The actual run wrapper writes independent run outcomes/diagnostics on all passes.
    assert len({result["run_id"] for result in results}) == 3
    assert all(result["outcome"] == "completed_with_errors" for result in results)
    for result in results:
        run_state = json.loads((state_dir / f"{result['run_id']}.json").read_text(encoding="utf-8"))
        assert run_state["outcome"] == "completed_with_errors"
        assert run_state["completed_at"] and run_state["duration_seconds"] >= 0
        assert result["providers"]["IN-NAT-CSIR"]["failed"] == 1
        assert result["providers"]["IN-NAT-BIRAC"]["relevant"] == 3

    with connect(db_path) as con:
        opportunities = con.execute("SELECT title,verification_status,deadline FROM opportunities ORDER BY id").fetchall()
        assert len(opportunities) == 3
        by_title = {row["title"]: row for row in opportunities}
        assert by_title["BIG grant call"]["verification_status"] == "verified"
        assert by_title["BIG grant call"]["deadline"] == "2027-02-28"
        assert by_title["SEED grant call"]["verification_status"] == "verified"
        review = by_title["BIRAC grant call lacking provider corroboration"]
        assert review["verification_status"] == "unverified"

        evidence = {row["field"]: row["value"] for row in con.execute(
            "SELECT field,value FROM fr_evidence WHERE opportunity_key=?",
            ("https://birac.nic.in/web/desc_new.php?call=big",))}
        assert evidence["amount_text"] == "up to Rs 65 lakh"
        assert evidence["application_url"] == BIG_APPLY_NEW
        assert evidence["deterministic_verification"] == "verified"

        events = con.execute("SELECT event_type,old_value,new_value,evidence FROM opportunity_events ORDER BY id").fetchall()
        event_types = [row["event_type"] for row in events]
        assert event_types.count("new_opportunity") == 3
        assert event_types.count("deadline_changed") == 1
        assert event_types.count("funding_amount_changed") == 1
        assert event_types.count("application_link_changed") == 1
        assert con.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 3
        assert con.execute("SELECT COUNT(*) FROM opportunity_events").fetchone()[0] == 6
        assert con.execute("SELECT COUNT(*) FROM fr_llm_usage WHERE run_id=?", (results[0]["run_id"],)).fetchone()[0] >= 3

        digest = con.execute("SELECT * FROM daily_digest_deliveries").fetchone()
        assert digest["status"] == "sent" and digest["external_message_id"] == "101"
        digest_items = con.execute(
            "SELECT e.event_type,o.title,x.section FROM daily_digest_events x "
            "JOIN opportunity_events e ON e.id=x.event_id "
            "JOIN opportunities o ON o.id=e.opportunity_id ORDER BY e.id").fetchall()
        assert {(row["title"], row["section"]) for row in digest_items} == {
            ("BIG grant call", "new"), ("SEED grant call", "new")}
        assert con.execute("SELECT COUNT(*) FROM notification_deliveries").fetchone()[0] == 0

        call_state = {row["opportunity_key"]: row for row in con.execute(
            "SELECT opportunity_key,needs_review FROM fr_call_state")}
        assert call_state["https://birac.nic.in/web/desc_new.php?call=review"]["needs_review"] == 1
        assert con.execute("SELECT notification_eligible FROM opportunity_registry_metadata "
                           "JOIN opportunities ON opportunities.id=opportunity_registry_metadata.opportunity_id "
                           "WHERE title=?", (review["title"],)).fetchone()[0] == 0

    # One digest is delivered for the India-local date; subsequent pipeline
    # invocations on that date do not resend it or create a second digest.
    assert len(transport.messages) == 1
    assert results[0]["notified"] == 1
    assert results[1]["notified"] == results[2]["notified"] == 0
    assert "BIG grant call" in transport.messages[0]
    assert "SEED grant call" in transport.messages[0]
    assert not any("lacking provider corroboration" in message for message in transport.messages)

    # Existing processing is idempotent after the update, and uncertain delivery
    # stays quarantined instead of being sent again on the third full run.
    assert results[1]["skipped"] >= 1  # SEED Groq failure does not erase its stored record
    assert results[2]["persisted"] == 3  # unchanged BIG, recovered SEED, and unverified candidate
    assert results[2]["updated"] == 0
    assert results[2]["notified"] == 0
