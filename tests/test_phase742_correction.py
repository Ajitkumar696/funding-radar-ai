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


def test_correction_preserves_records_links_identity_and_evidence(tmp_path: Path):
    db_path = tmp_path / "audit.sqlite3"
    tracker = ChangeTracker(db_path)
    for index, (url, title) in enumerate(zip(URLS, TITLES)):
        tracker.apply({
            "title": title, "source_agency": "Test provider", "official_source_url": url,
            "official_detail_url": url, "source_provider_id": "TEST", "summary": "source",
            "title_evidence": title, "summary_evidence": "source",
            "opportunity_identity": f"test:{index}", "discovered_at": "2026-12-06T00:00:00Z",
        })

    assert apply_corrections(db_path) == {"records_corrected": 4}
    with connect(db_path) as con:
        rows = con.execute(
            "select opportunity_id,record_classification,notification_eligible,"
            "canonical_opportunity_identity,deadline_evidence_url "
            "from opportunity_registry_metadata order by opportunity_id").fetchall()
        count = con.execute("select count(*) from opportunities").fetchone()[0]
    assert count == 4
    assert [row[1] for row in rows] == ["homepage", "listing_page", "programme_page", "individual_opportunity"]
    assert [row[2] for row in rows] == [0, 0, 0, 1]
    assert rows[1][3] == rows[3][3]
    assert rows[3][4] == URLS[3]


def test_non_opportunity_records_cannot_create_pending_notification_events(tmp_path: Path):
    db_path = tmp_path / "notifications.sqlite3"
    tracker = ChangeTracker(db_path)
    for index, (url, title) in enumerate(zip(URLS, TITLES)):
        tracker.apply({
            "title": title, "source_agency": "Test provider", "official_source_url": url,
            "source_provider_id": "TEST", "title_evidence": title,
            "opportunity_identity": f"test:{index}",
        })
    apply_corrections(db_path)
    pending = tracker.pending_events()
    assert {row["opportunity_id"] for row in pending} == {4}
