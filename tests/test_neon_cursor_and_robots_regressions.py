import pytest
from urllib.robotparser import RobotFileParser

from storage.database import PostgresCursor
from radar_patch.robots import robots_can_fetch


class FakeRawCursor:
    description = [("id",), ("name",)]

    def __init__(self, rows):
        self.rows = iter(rows)

    def fetchone(self):
        return next(self.rows, None)


def test_postgres_cursor_supports_iteration():
    cursor = PostgresCursor(FakeRawCursor([(1, "first"), (2, "second")]))
    rows = list(cursor)

    assert len(rows) == 2
    assert rows[0][0] == 1
    assert rows[0]["name"] == "first"
    assert rows[1][0] == 2
    assert rows[1]["name"] == "second"


def test_postgres_cursor_iteration_stops_cleanly():
    cursor = PostgresCursor(FakeRawCursor([(1, "first")]))
    iterator = iter(cursor)

    assert next(iterator)[0] == 1
    with pytest.raises(StopIteration):
        next(iterator)


def make_parser(rules):
    parser = RobotFileParser()
    parser.parse(("User-agent: *", *rules))
    return parser


def test_robots_path_allow_and_disallow():
    parser = make_parser(("Disallow: /private", "Allow: /private/public"))

    assert not robots_can_fetch(
        parser, "FundingRadarBot/1.0", "https://agency.test/private/data"
    )
    assert robots_can_fetch(
        parser, "FundingRadarBot/1.0", "https://agency.test/private/public/call"
    )


def test_robots_equal_specificity_allow_wins():
    parser = make_parser(("Disallow: /call", "Allow: /call"))

    assert robots_can_fetch(
        parser, "FundingRadarBot/1.0", "https://agency.test/call"
    )


def test_robots_query_string_is_included_in_matching():
    parser = make_parser(("Disallow: /search?private=1",))

    assert not robots_can_fetch(
        parser, "FundingRadarBot/1.0",
        "https://agency.test/search?private=1"
    )
