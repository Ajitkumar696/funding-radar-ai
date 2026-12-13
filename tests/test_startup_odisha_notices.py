import sqlite3

from services.startup_odisha_notices import (
    NOTICE_URL,
    REVIEW_REASON,
    parse_startup_odisha_notices,
    persist_notices,
)

HTML = """
<table>
<tr><th>Sl. No.</th><th>Title</th><th>Start Date</th>
<th>End Date</th><th>Download</th></tr>
<tr><td>1</td>
<td>ANUSANDHAN NATIONAL RESEARCH FOUNDATION (ANRF)</td>
<td>10/06/2026</td><td>22/01/2027</td>
<td><a href="/wp-content/uploads/2026/08/ANRF_Ganjam_Final-1.pptx">Download</a></td>
</tr>
</table>
"""


def test_notice_parser_keeps_notice_dates_separate_from_deadline():
    notices = parse_startup_odisha_notices(HTML, NOTICE_URL)
    assert len(notices) == 1
    notice = notices[0]
    assert notice["title"] == "ANUSANDHAN NATIONAL RESEARCH FOUNDATION (ANRF)"
    assert notice["notice_start_date"] == "2026-06-10"
    assert notice["notice_end_date"] == "2027-01-22"
    assert "deadline" not in notice
    assert notice["record_type"] == "provider_notice"
    assert notice["attachment_url"].endswith("ANRF_Ganjam_Final-1.pptx")


def test_external_attachment_is_not_accepted():
    html = HTML.replace(
        "/wp-content/uploads/2026/08/ANRF_Ganjam_Final-1.pptx",
        "https://example.com/not-a-startup-odisha-file.pdf",
    )
    notice = parse_startup_odisha_notices(html, NOTICE_URL)[0]
    assert notice["attachment_url"] is None


def test_persistence_is_idempotent_and_queues_review():
    notices = parse_startup_odisha_notices(HTML, NOTICE_URL)
    con = sqlite3.connect(":memory:")
    con.execute("""
        CREATE TABLE fr_review_queue (
            url TEXT, reason TEXT, provider TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(url, reason)
        )
    """)

    persist_notices(con, notices)
    persist_notices(con, notices)

    row = con.execute("""
        SELECT title, notice_start_date, notice_end_date, review_status
        FROM fr_provider_notice
    """).fetchone()
    assert row == (
        "ANUSANDHAN NATIONAL RESEARCH FOUNDATION (ANRF)",
        "2026-06-10", "2027-01-22", "pending",
    )

    queued = con.execute(
        "SELECT url, reason, provider FROM fr_review_queue"
    ).fetchall()
    assert len(queued) == 1
    assert queued[0][1] == REVIEW_REASON
    assert queued[0][2] == "IN-OD-STARTUP-ODISHA"
