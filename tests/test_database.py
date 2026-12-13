"""Focused persistence tests using only Python's standard library."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from models.opportunity import (
    ApplicantProfile,
    EligibilityRule,
    FundingInstrument,
    FundingScheme,
    NotificationStatus,
    Opportunity,
    VerificationStatus,
)
from storage.database import (
    connect,
    initialize_database,
    insert_applicant_profile,
    insert_eligibility_rule,
    insert_funding_scheme,
    insert_opportunity,
    set_notification_status,
)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "radar.sqlite3"
        initialize_database(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_initialization_creates_schema_without_replacing_data(self):
        with closing(connect(self.db_path)) as connection:
            names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        expected = {
            "funding_schemes", "opportunities", "applicant_profiles",
            "eligibility_rules", "eligibility_evidence",
            "notification_deliveries", "schema_version",
        }
        self.assertTrue(expected.issubset(names))

        scheme_id = insert_funding_scheme(
            FundingScheme("ANRF Core Research Grant", "ANRF", FundingInstrument.GRANT),
            self.db_path,
        )
        initialize_database(self.db_path)
        with closing(connect(self.db_path)) as connection:
            self.assertEqual(
                connection.execute("SELECT id FROM funding_schemes").fetchone()[0],
                scheme_id,
            )

    def test_opportunity_insert_is_deduplicated_by_official_url(self):
        opportunity = Opportunity(
            title="Research call",
            official_source_url="https://agency.gov.in/call/123",
            verification_status=VerificationStatus.VERIFIED,
            verified_at="2026-12-05T09:00:00Z",
        )
        first_id = insert_opportunity(opportunity, self.db_path)
        second_id = insert_opportunity(opportunity, self.db_path)
        self.assertEqual(first_id, second_id)
        with closing(connect(self.db_path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 1)

    def test_applicant_and_eligibility_evidence_keep_unknown_distinct(self):
        applicant_id = insert_applicant_profile(
            ApplicantProfile(
                name="Research startup", applicant_type="startup", stage="seed",
                trl=4, state="Karnataka", dpiit_status=True, previous_funding=False,
            ),
            self.db_path,
        )
        opportunity_id = insert_opportunity(
            Opportunity("Open call", "https://agency.gov.in/call/open"), self.db_path
        )
        insert_eligibility_rule(
            EligibilityRule(
                opportunity_id=opportunity_id,
                rule_type="restriction",
                condition="Applicant must be a DPIIT-recognized startup",
                condition_status="unknown",
                evidence_text="Recognition requirement is not clear on the source page.",
                evidence_url="https://agency.gov.in/call/open/guidelines.pdf",
            ),
            self.db_path,
        )
        with closing(connect(self.db_path)) as connection:
            applicant = connection.execute(
                "SELECT * FROM applicant_profiles WHERE id=?", (applicant_id,)
            ).fetchone()
            rule = connection.execute("SELECT * FROM eligibility_rules").fetchone()
            evidence = connection.execute("SELECT * FROM eligibility_evidence").fetchone()
        self.assertEqual(applicant["trl"], 4)
        self.assertEqual(applicant["dpiit_status"], 1)
        self.assertEqual(applicant["previous_funding"], 0)
        self.assertEqual(rule["rule_type"], "restriction")
        self.assertEqual(rule["condition_status"], "unknown")
        self.assertEqual(evidence["verification_status"], "unverified")

    def test_notification_status_is_separate_and_tracks_retries(self):
        opportunity_id = insert_opportunity(
            Opportunity("Call", "https://agency.gov.in/call/notify"), self.db_path
        )
        set_notification_status(
            opportunity_id, "telegram", NotificationStatus.FAILED,
            error_message="Temporary network failure", db_path=self.db_path,
        )
        set_notification_status(
            opportunity_id, "telegram", NotificationStatus.SENT,
            external_message_id="tg-123", db_path=self.db_path,
        )
        with closing(connect(self.db_path)) as connection:
            delivery = connection.execute("SELECT * FROM notification_deliveries").fetchone()
            opportunity = connection.execute(
                "SELECT verification_status FROM opportunities WHERE id=?", (opportunity_id,)
            ).fetchone()
        self.assertEqual(delivery["status"], "sent")
        self.assertEqual(delivery["attempt_count"], 2)
        self.assertIsNotNone(delivery["delivered_at"])
        self.assertEqual(delivery["external_message_id"], "tg-123")
        self.assertEqual(opportunity["verification_status"], "unverified")

    def test_database_constraints_reject_invalid_trl_and_unverified_timestamp(self):
        with self.assertRaises(sqlite3.IntegrityError):
            insert_applicant_profile(
                ApplicantProfile("Bad TRL", "startup", trl=10), self.db_path
            )
        with self.assertRaises(sqlite3.IntegrityError):
            insert_opportunity(
                Opportunity(
                    "Bad verified record", "https://agency.gov.in/call/bad",
                    verification_status=VerificationStatus.VERIFIED,
                ),
                self.db_path,
            )


if __name__ == "__main__":
    unittest.main()
