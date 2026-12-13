"""Export opportunity source records to a human-review CSV without DB writes."""
import argparse
import csv
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from storage.database import DEFAULT_DB_PATH
QUEUE_PATH = PROJECT_ROOT / "ml" / "dataset" / "labeling_queue.csv"
COLUMNS = [
    "record_id", "provider", "source_url", "title", "description",
    "current_status", "current_classification", "manual_label", "reviewer_notes",
    "reviewer_id", "reviewed_at_utc",
]

QUERY = """
SELECT o.id AS record_id,
       COALESCE(m.source_provider_id, o.source_agency, '') AS provider,
       COALESCE(m.official_detail_url, o.official_source_url, '') AS source_url,
       o.title,
       COALESCE(e.summary_evidence, o.summary, '') AS description,
       COALESCE(s.status, o.verification_status, '') AS current_status,
       COALESCE(m.record_classification, '') AS current_classification
FROM opportunities AS o
LEFT JOIN opportunity_registry_metadata AS m ON m.opportunity_id = o.id
LEFT JOIN opportunity_state AS s ON s.opportunity_id = o.id
LEFT JOIN opportunity_source_evidence AS e ON e.opportunity_id = o.id
WHERE COALESCE(m.official_detail_url, o.official_source_url, '') <> ''
ORDER BY o.id
"""


def read_existing_queue(path):
    """Load prior reviewer work keyed by the stable database record ID."""
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return {str(row.get("record_id", "")): row for row in csv.DictReader(handle)
                if row.get("record_id", "")}


def export_records(db_path=DEFAULT_DB_PATH, output_path=QUEUE_PATH):
    """Read DB through SQLite URI mode=ro and write/refresh the review queue."""
    output_path = Path(output_path)
    prior_rows = read_existing_queue(output_path)
    # mode=ro prevents SQLite from creating a missing DB or accepting writes.
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as connection:
        connection.row_factory = sqlite3.Row
        rows = [dict(row) for row in connection.execute(QUERY)]

    output = []
    current_ids = {str(row["record_id"]) for row in rows}
    for row in rows:
        old = prior_rows.get(str(row["record_id"]), {})
        row["manual_label"] = old.get("manual_label", "")
        row["reviewer_notes"] = old.get("reviewer_notes", "")
        row["reviewer_id"] = old.get("reviewer_id", "")
        row["reviewed_at_utc"] = old.get("reviewed_at_utc", "")
        output.append(row)
    # Retain reviewer work when its source record is no longer in SQLite.
    for record_id, old in prior_rows.items():
        if record_id not in current_ids:
            output.append({column: old.get(column, "") for column in COLUMNS})
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(output)
    print(f"Exported {len(output)} records to {output_path}")
    print("Existing manual labels and reviewer notes were preserved by record_id.")
    print("Current classifications are unverified context; review and label manually.")
    return len(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DB_PATH,
                        help="SQLite database to read (default: project database)")
    parser.add_argument("--output", type=Path, default=QUEUE_PATH,
                        help="CSV review queue destination")
    args = parser.parse_args()
    export_records(args.database, args.output)


if __name__ == "__main__":
    main()




