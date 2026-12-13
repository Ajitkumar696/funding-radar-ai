from pathlib import Path

from services.change_tracker import ChangeTracker
from services.phase742_correction import apply_corrections
from storage.database import connect

URLS = [
    "https://anrf.gov.in/",
    "https://www.csir.res.in/en/news-call-for-proposals-announcements?page=1",
    "https://www.birac.nic.in/big.php",
    "https://www.csir.res.in/en/News/Call-for-proposals/Announcements/call-proposals-india-eu-ttc-call-recycling-ev-batteries-last",
]
TITLES = [
    "Prime Minister Early Career Research Grant",
    "Call For Proposals on India-EU TTC Call for RECYCLING OF EV BATTERIES",
    "Biotechnology Ignition Grant Scheme (BIG)",
    "Call For Proposals on India-EU TTC Call for RECYCLING OF EV BATTERIES",
]


def seeded_tracker(tmp_path: Path):
    db_path = tmp_path / "dedup.sqlite3"
    tracker = ChangeTracker(db_path)
    for index, (url, title) in enumerate(zip(URLS, TITLES)):
        tracker.apply({
            "title": title, "source_agency": "Test provider", "official_source_url": url,
            "source_provider_id": "TEST", "title_evidence": title,
            "opportunity_identity": f"test:{index}",
        })
    apply_corrections(db_path)
    return db_path, tracker


def test_repeated_detail_discovery_links_existing_record_and_preserves_history(tmp_path: Path):
    db_path, tracker = seeded_tracker(tmp_path)
    with connect(db_path) as con:
        before_events = con.execute("select count(*) from opportunity_events").fetchone()[0]
        before_evidence = con.execute(
            "select title_evidence,summary_evidence,evidence_url from opportunity_source_evidence "
            "where opportunity_id=4").fetchone()

    alternate_url = "https://www.csir.res.in/en/alternate-detail-path"
    outcome = tracker.apply({
        "title": TITLES[3], "source_agency": "Council of Scientific and Industrial Research",
        "official_source_url": alternate_url, "official_detail_url": URLS[3],
        "source_provider_id": "IN-NAT-CSIR",
        "canonical_opportunity_identity": "IN-NAT-CSIR:call for proposals on india eu ttc call for recycling of ev batteries",
        "deadline": "2026-09-15", "date_evidence": "Submission Window: 15 September 2026",
        "deadline_evidence_url": URLS[3],
    })
    assert outcome["created"] is False
    assert outcome["opportunity_id"] == 4
    with connect(db_path) as con:
        assert con.execute("select count(*) from opportunities").fetchone()[0] == 4
        assert con.execute("select count(*) from opportunity_events").fetchone()[0] > before_events
        after_evidence = con.execute(
            "select title_evidence,summary_evidence,evidence_url from opportunity_source_evidence "
            "where opportunity_id=4").fetchone()
        assert after_evidence[0] == before_evidence[0]
        assert after_evidence[1] == before_evidence[1]
        assert con.execute("select deadline from opportunities where id=4").fetchone()[0] == "2026-09-15"


def test_different_same_provider_opportunity_stays_separate(tmp_path: Path):
    db_path, tracker = seeded_tracker(tmp_path)
    outcome = tracker.apply({
        "title": "Different CSIR Research Call", "source_agency": "Council of Scientific and Industrial Research",
        "official_source_url": "https://www.csir.res.in/en/News/Call-for-proposals/Announcements/different-call",
        "official_detail_url": "https://www.csir.res.in/en/News/Call-for-proposals/Announcements/different-call",
        "source_provider_id": "IN-NAT-CSIR",
        "canonical_opportunity_identity": "IN-NAT-CSIR:different csir research call",
        "title_evidence": "Different CSIR Research Call",
    })
    assert outcome["created"] is True
    with connect(db_path) as con:
        assert con.execute("select count(*) from opportunities").fetchone()[0] == 5


def test_non_opportunity_records_are_not_pending_alerts(tmp_path: Path):
    db_path, tracker = seeded_tracker(tmp_path)
    pending = tracker.pending_events()
    assert {row["opportunity_id"] for row in pending} == {4}
