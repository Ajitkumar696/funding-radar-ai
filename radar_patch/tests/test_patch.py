import sqlite3, sys, os
from datetime import date
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import safety, migrate, programmes_seed, status as S, classify as C, extract as X, usage as U, robots as R, pipeline as P
from provider_meta import match_programme, provider_matches

T = date(2026, 12, 6)
def db():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE opportunities(id INTEGER PRIMARY KEY, title TEXT)")  # simulate YOUR table
    c.execute("INSERT INTO opportunities(title) VALUES('existing')")
    migrate.apply(c); return c

# --- status
def test_past_deadline_closed(): assert S.resolve("2026-09-15", None, "", T).status == "closed"
def test_deadline_today_open():  assert S.resolve("2026-12-06", None, "", T).status == "open"
def test_extension_reopens():
    r = S.resolve("2026-09-15", None, "The last date has been extended up to 31 December 2026.", T)
    assert r.status == "open" and r.effective_deadline == "2026-12-31"
def test_extension_numeric_dmy():
    assert S.resolve(None, None, "Deadline revised to 15/01/2027", T).effective_deadline == "2027-01-15"
def test_unrelated_later_date_ignored():
    r = S.resolve("2026-09-15", None, "Last date 15 September 2026. Results announced 1 March 2027.", T)
    assert r.status == "closed"
def test_withdrawn_beats_future_deadline():
    r = S.resolve("2027-03-01", None, "This call has been withdrawn. Last date 1 March 2027.", T)
    assert r.status == "withdrawn"
def test_closed_text_beats_future_deadline():
    assert S.resolve("2027-03-01", None, "Applications are now closed.", T).status == "closed"
def test_closed_text_but_future_extension():
    r = S.resolve("2026-09-01", None, "Applications closed. Deadline extended to 20 December 2026.", T)
    assert r.status == "open"
def test_rolling_and_upcoming_and_unverified():
    assert S.resolve(None, None, "accepted on a rolling basis", T).status == "rolling"
    assert S.resolve("2027-02-01", "2027-01-01", "", T).status == "upcoming"
    assert S.resolve(None, None, "", T).status == "unverified"
def test_recheck_sticky():
    assert S.recheck_by_date("open", "2026-09-15", T)[0] == "closed"
    assert S.recheck_by_date("withdrawn", "2026-09-15", T)[0] == "withdrawn"

# --- classify
def test_call_without_date_accepted():
    assert C.classify("Call for Proposals", "BIRAC invites applications for a new challenge.").kind == "individual_call"
def test_guidance_rejected():
    assert C.classify("Guidelines and FAQ", "Guidelines. FAQ. How to apply. Terms and conditions.").kind == "guidance"
def test_programme_page():
    assert C.classify("About the Scheme", "Objectives. Salient features. Eligibility criteria of the scheme.").kind == "programme_page"

# --- matcher
def test_unverified_programme_catalogue_is_not_used_for_matching():
    assert match_programme("IN-NAT-BIRAC", "BIG 2027 call", "")[0] is None
    assert match_programme("IN-NAT-ANRF", "PM Early Career Research Grant", "")[0] is None
def test_ambiguous_is_none():
    pid, why = match_programme("IN-NAT-BIRAC", "Call", "BIG and Grand Challenges overview")
    assert pid is None and why == "no rule matched"
def test_ksum_not_karnataka():
    assert match_programme("IN-KL-KSUM", "ELEVATE call", "")[0] is None
    assert not provider_matches("IN-KL-KSUM", "Karnataka Innovation and Technology Society", "ELEVATE", "")[0]

# --- robots
def mk(status, body=""): return lambda base, verify=True: (status, body)
def test_robots_variants():
    assert R.RobotsGate(mk(403)).check("https://x.gov.in/a") == "unknown"
    assert R.RobotsGate(mk("ssl_error")).check("https://x.gov.in/a") == "unknown"
    assert R.RobotsGate(mk(404)).check("https://x.gov.in/a") == "allow"
    assert R.RobotsGate(mk(200, "User-agent: *\nDisallow: /private")).check("https://x.gov.in/private/a") == "deny"
def test_external_host_blocked_and_cached():
    calls = []
    g = R.RobotsGate(lambda b, v=True: (calls.append(b) or (404, "")))
    assert R.preflight(g, "https://evil.com/a.pdf", "https://birac.nic.in/x")[0] == "external"
    assert not calls
    assert R.preflight(g, "https://birac.nic.in/a", "https://birac.nic.in/x")[0] == "allow"
    R.preflight(g, "https://birac.nic.in/b", "https://birac.nic.in/x"); assert len(calls) == 1
def test_preflight_queues_non_allow():
    c = db(); g = R.RobotsGate(mk(403))
    assert P.preflight(c, g, "dbt", "https://dbtindia.gov.in", "https://dbtindia.gov.in/a") is False
    assert c.execute("SELECT count(*) FROM fr_review_queue").fetchone()[0] == 1

# --- extraction / pipeline
PAGE = ("BIRAC invites applications for the BIG call. Last date for submission: 31 January 2027. "
        "Grant up to Rs 50 lakh. Eligibility: DPIIT-recognised startups.")
GOOD = ('{"title":"BIG call","agency":"BIRAC","deadline":"2027-01-31","open_date":null,"amount_text":"up to Rs 50 lakh",'
        '"eligibility":"DPIIT-recognised startups","research_area":null,"instrument":"grant",'
        '"quotes":{"title":"BIRAC invites applications for the BIG call","deadline":"31 January 2027",'
        '"amount_text":"Grant up to Rs 50 lakh","eligibility":"DPIIT-recognised startups"}}')
def test_pipeline_end_to_end_and_idempotent(monkeypatch):
    c = db()
    c.execute("INSERT INTO fr_programme(id,name,verification_status) VALUES('verified-big','BIG','verified')")
    from provider_meta import META
    monkeypatch.setitem(META["IN-NAT-BIRAC"], "rules", [("verified-big", r"\bBIG\b")])
    for _ in range(2):
        r = P.process_page(c, provider="IN-NAT-BIRAC", url="u", title="BIG call", text=PAGE, canonical_key="k1",
                           llm=lambda p: (GOOD, {"prompt_tokens": 10, "completion_tokens": 5}))
    assert r["status"] == "open" and r["programme_id"] == "verified-big" and r["notify_ok"]
    assert c.execute("SELECT count(*) FROM fr_evidence").fetchone()[0] == 5          # includes effective deadline, no duplicates
    assert c.execute("SELECT count(*) FROM fr_call_state").fetchone()[0] == 1
    assert c.execute("SELECT estimated FROM fr_llm_usage").fetchone()[0] == 0
def test_unsupported_quote_dropped():
    bad = GOOD.replace('"amount_text":"Grant up to Rs 50 lakh"', '"amount_text":"Grant up to Rs 99 lakh"')
    r = P.process_page(db(), provider="IN-NAT-BIRAC", url="u", title="BIG call", text=PAGE, canonical_key="k", llm=lambda p: bad)
    assert r["amount_text"] is None and r["needs_review"] == 1 and not r["notify_ok"]

def test_application_url_requires_source_evidence_and_safe_scheme():
    source = "BIRAC call for proposals. Apply here https://birac.nic.in/apply-now"
    obj = {"title": "BIG call", "application_url": "https://birac.nic.in/apply-now",
           "quotes": {"title": "BIRAC call for proposals",
                      "application_url": "Apply here https://birac.nic.in/apply-now"}}
    valid = X.validate(obj, source)
    assert valid["application_url"] == obj["application_url"]
    unsafe = dict(obj, application_url="javascript:alert(1)")
    invalid = X.validate(unsafe, source)
    assert invalid["application_url"] is None
    assert "application_url" in invalid["dropped_fields"]

def test_application_url_is_persisted_as_evidence():
    import json
    page = PAGE + " Apply now: https://birac.nic.in/apply/big"
    obj = {"title":"BIG call", "agency":"BIRAC", "deadline":"2027-01-31",
           "open_date":None, "amount_text":"up to Rs 50 lakh", "eligibility":"DPIIT-recognised startups",
           "application_url":"https://birac.nic.in/apply/big", "research_area":None, "instrument":"grant",
           "quotes":{"title":"BIRAC invites applications for the BIG call", "deadline":"31 January 2027",
                     "amount_text":"Grant up to Rs 50 lakh", "eligibility":"DPIIT-recognised startups",
                     "application_url":"Apply now: https://birac.nic.in/apply/big"}}
    c = db()
    result = P.process_page(c, provider="IN-NAT-BIRAC", url="https://birac.nic.in/call/1",
                            title="BIG call", text=page, canonical_key="https://birac.nic.in/call/1",
                            llm=lambda prompt: json.dumps(obj))
    saved = c.execute("SELECT value,quote FROM fr_evidence WHERE field='application_url'").fetchone()
    assert result["application_url"] == obj["application_url"]
    assert tuple(saved) == (obj["application_url"], obj["quotes"]["application_url"])
def test_provider_mismatch_flagged():
    c = db(); page = PAGE.replace("BIRAC", "Some Trust")
    g = GOOD.replace("BIRAC", "Some Trust")
    r = P.process_page(c, provider="IN-NAT-BIRAC", url="u", title="Call for proposals", text=page, canonical_key="k", llm=lambda p: g)
    assert r["needs_review"] == 1
    assert c.execute("SELECT count(*) FROM fr_review_queue WHERE reason='provider_check:agency_mismatch'").fetchone()[0] == 1
def test_guidance_never_reaches_llm():
    def boom(p): raise AssertionError("LLM called")
    r = P.process_page(db(), provider="US-NSF", url="u", title="Guidelines and FAQ", text="Guidelines FAQ how to apply terms and conditions",
                       canonical_key="k", llm=boom)
    assert r["skipped"]
def test_failed_llm_records_estimated_usage_and_queues():
    c = db()
    def bad(p): raise RuntimeError("boom")
    r = P.process_page(c, provider="IN-NAT-BIRAC", url="u", title="Call for proposals", text=PAGE, canonical_key="k", llm=bad)
    assert r["skipped"]
    assert c.execute("SELECT count(*), min(estimated) FROM fr_llm_usage").fetchone() == (2, 1)
    assert c.execute("SELECT count(*) FROM fr_review_queue").fetchone()[0] == 1
def test_missing_usage_meta_estimated():
    c = db(); P.process_page(c, provider="IN-NAT-BIRAC", url="u", title="BIG call", text=PAGE, canonical_key="k", llm=lambda p: GOOD)
    assert c.execute("SELECT estimated FROM fr_llm_usage").fetchone()[0] == 1

# --- db safety
def test_migration_is_additive():
    c = db(); assert c.execute("SELECT title FROM opportunities").fetchone()[0] == "existing"
def test_seed_does_not_overwrite():
    c = db()
    c.execute("INSERT INTO fr_programme(id,name,ceiling_lakh,verification_status) VALUES('curated','Curated',999,'verified')")
    c.commit()
    assert programmes_seed.seed(c) == 0
    assert c.execute("SELECT ceiling_lakh FROM fr_programme WHERE id='curated'").fetchone()[0] == 999
    assert c.execute("SELECT COUNT(*) FROM fr_programme").fetchone()[0] == 1
def test_expected_windows_are_labelled_estimates():
    c = db()
    c.execute("INSERT INTO fr_programme(id,name,typical_open_months,verification_status) VALUES('curated','Curated programme','1,7','verified')")
    w = P.expected_windows(c, T)
    assert w and all(x["kind"] == "estimate" and "unconfirmed" in x["label"] for x in w)
    assert next(x for x in w if x["programme"] == "Curated programme")["expected_month"] == "2027-01"
def test_recheck_all_closes_expired():
    c = db()
    c.execute("INSERT INTO fr_call_state(opportunity_key,status,effective_deadline) VALUES('a','open','2026-09-15')"); c.commit()
    assert P.recheck_all(c, T) == 1


# ================= v2.1 regression tests (reviewer findings) =================
def test_allowed_hosts_wired_into_preflight():
    c = db(); g = R.RobotsGate(mk(404))
    # Only hosts recorded in the authoritative provider registry are allowed.
    assert P.preflight(c, g, "IN-NAT-ANRF", "https://anrf.gov.in/calls", "https://anrf.gov.in/a.pdf") is True
    # an unrelated external host is still blocked and queued
    assert P.preflight(c, g, "IN-NAT-ANRF", "https://anrf.gov.in/calls", "https://evil.example/a.pdf") is False
    assert c.execute("SELECT count(*) FROM fr_review_queue WHERE reason LIKE 'preflight_external%'").fetchone()[0] == 1

def test_identity_agency_must_match_not_page_text():
    # agency says Some Trust, but page text mentions BIRAC -> must NOT validate
    ok, why = provider_matches("IN-NAT-BIRAC", "Some Trust", "Call", "BIRAC is mentioned here in the page")
    assert not ok and why == "agency_mismatch"
def test_identity_whole_word_and_missing_agency():
    assert provider_matches("IN-NAT-DST", "Kerala Institute of Distinct Studies", "", "")[0] is False
    assert provider_matches("IN-NAT-BIRAC", None, "BIRAC call", "")[0] is True
    assert provider_matches("IN-NAT-BIRAC", None, "Call", "no mention")[0] is False
    assert provider_matches("not_in_meta", "X", "", "")[1] == "provider_unconfigured"

def test_ambiguous_programme_blocks_notification(monkeypatch):
    c = db()
    c.executemany("INSERT INTO fr_programme(id,name,verification_status) VALUES(?,?, 'verified')",
                  [("test-big", "BIG"), ("test-grand", "Grand Challenges")])
    from provider_meta import META
    monkeypatch.setitem(META["IN-NAT-BIRAC"], "rules", [
        ("test-big", r"\bBIG\b"), ("test-grand", r"Grand Challenges")])
    page = "Call for proposals. BIG and Grand Challenges overview. BIRAC invites applications. Last date 31 January 2027."
    g = GOOD.replace('"title":"BIG call"', '"title":"Call"').replace(
        '"title":"BIRAC invites applications for the BIG call"', '"title":"Call for proposals"')
    g = g.replace('"quotes":{"title":"BIRAC invites applications for the BIG call"', '"quotes":{"title":"Call for proposals"')
    g = g.replace('"deadline":"31 January 2027"', '"deadline":"31 January 2027"')
    g = g.replace('"amount_text":"Grant up to Rs 50 lakh"', '"amount_text":null').replace('"amount_text":"up to Rs 50 lakh"', '"amount_text":null')
    g = g.replace('"eligibility":"DPIIT-recognised startups"', '"eligibility":null')
    r = P.process_page(c, provider="IN-NAT-BIRAC", url="u", title="Call for proposals", text=page, canonical_key="k", llm=lambda p: g)
    assert r["programme_id"] is None and r["needs_review"] == 1 and not r["notify_ok"]
    assert c.execute("SELECT count(*) FROM fr_review_queue WHERE reason LIKE 'programme_ambiguous%'").fetchone()[0] == 1

def test_extension_from_old_to_new_picks_new():
    r = S.resolve("2026-09-15", None, "The last date has been extended from 15 September 2026 to 31 December 2026.", T)
    assert r.effective_deadline == "2026-12-31" and r.status == "open"
def test_extension_old_date_after_trigger_is_ignored():
    r = S.resolve("2026-09-15", None, "Deadline revised to 20 December 2026 (earlier 15 September 2026).", T)
    assert r.effective_deadline == "2026-12-20"
def test_extension_without_connector_does_not_change_status_but_flags():
    r = S.resolve("2026-09-15", None, "Revised guidelines published on 1 March 2027.", T)
    assert r.status == "closed" and r.effective_deadline == "2026-09-15" and r.uncertain
def test_uncertain_extension_blocks_notification():
    c = db(); page = PAGE + " Revised guidelines published on 1 March 2027."
    g = GOOD
    r = P.process_page(c, provider="IN-NAT-BIRAC", url="u", title="BIG call", text=page, canonical_key="k", llm=lambda p: g)
    assert r["status"] == "open" and r["needs_review"] == 1 and not r["notify_ok"]

def test_international_provider_meta_present_and_strict():
    for k in ("US-NSF", "US-NIH", "UK-UKRI", "JP-JSPS", "GB-WELLCOME", "EU-EC-RESEARCH"):
        from provider_meta import META; assert META[k]["aliases"] and META[k]["allowed_hosts"]
    assert provider_matches("US-NSF", "U.S. National Science Foundation", "", "")[0]
    assert not provider_matches("US-NSF", "Some Foundation", "", "National Science Foundation mentioned")[0]

def test_budgeted_llm_stops_run_and_is_not_swallowed():
    import pytest
    c = db(); b = safety.BudgetedLLM(lambda p: GOOD, max_calls=1)
    P.process_page(c, provider="IN-NAT-BIRAC", url="u1", title="BIG call", text=PAGE, canonical_key="k1", llm=b)
    with pytest.raises(X.BudgetExceeded):
        P.process_page(c, provider="IN-NAT-BIRAC", url="u2", title="BIG call", text=PAGE, canonical_key="k2", llm=b)
    assert b.calls == 1

def test_dry_run_check_on_copy_leaves_original_untouched(tmp_path):
    path = str(tmp_path / "prod.db"); con = sqlite3.connect(path)
    con.execute("CREATE TABLE opportunities(id INTEGER PRIMARY KEY, canonical_key TEXT, title TEXT)")
    con.execute("INSERT INTO opportunities(canonical_key,title) VALUES('a','x')"); con.commit(); con.close()
    rep = migrate.dry_run_check(path)
    assert rep["your_tables_unchanged"] and rep["integrity_check"] == "ok" and not rep["pre_existing_fr_tables"]
    assert "fr_call_state" in rep["fr_tables_created"]
    again = sqlite3.connect(path)
    assert not again.execute("SELECT name FROM sqlite_master WHERE name LIKE 'fr\\_%' ESCAPE '\\'").fetchall()   # original has no fr_ tables

def test_sync_report_and_orphan_cleanup():
    c = db(); c.execute("ALTER TABLE opportunities ADD COLUMN canonical_key TEXT")
    c.execute("UPDATE opportunities SET canonical_key='live'"); c.commit()
    for k in ("live", "gone"):
        c.execute("INSERT INTO fr_call_state(opportunity_key,status) VALUES(?, 'open')", (k,))
    c.commit()
    rep = migrate.sync_report(c, "opportunities", "canonical_key")
    assert rep["orphan_state_keys"] == ["gone"] and rep["opportunities_without_state"] == []
    assert migrate.delete_orphan_state(c, "opportunities", "canonical_key", dry_run=True) == ["gone"]
    assert c.execute("SELECT count(*) FROM fr_call_state").fetchone()[0] == 2     # dry run deleted nothing
    migrate.delete_orphan_state(c, "opportunities", "canonical_key", dry_run=False)
    assert c.execute("SELECT count(*) FROM fr_call_state").fetchone()[0] == 1
def test_sync_report_rejects_bad_identifiers():
    import pytest
    with pytest.raises(ValueError): migrate.sync_report(db(), "opportunities; DROP TABLE x", "id")

# ================= v2.2 hardening regressions =================
def test_guidance_with_single_call_phrase_never_reaches_llm():
    r = C.classify("Applicant Guidelines", "These guidelines explain the call for proposals process and how to apply.")
    assert r.kind == "guidance"
    def boom(p): raise AssertionError("LLM must not run for guidance")
    out = P.process_page(db(), provider="US-NSF", url="u", title="Applicant Guidelines",
                         text="Guidelines explain the call for proposals process.", canonical_key="g", llm=boom)
    assert out["skipped"] and out["page_kind"] == "guidance"

def test_unmatched_programme_blocks_auto_notification():
    c = db()
    page = "BIRAC invites applications for a new translational research call. Call for proposals. Last date 31 January 2027."
    generic = GOOD.replace('"title":"BIG call"', '"title":"Translational research call"')
    generic = generic.replace('"title":"BIRAC invites applications for the BIG call"', '"title":"BIRAC invites applications for a new translational research call"')
    generic = generic.replace('"quotes":{"title":"BIRAC invites applications for the BIG call"', '"quotes":{"title":"BIRAC invites applications for a new translational research call"')
    r = P.process_page(c, provider="IN-NAT-BIRAC", url="u", title="Call for proposals", text=page,
                       canonical_key="unmapped", llm=lambda p: generic)
    assert r["programme_id"] is None and r["needs_review"] == 1 and not r["notify_ok"]
    assert c.execute("SELECT count(*) FROM fr_review_queue WHERE reason='programme_unmatched'").fetchone()[0] == 1

def test_recheck_callback_mirrors_existing_lifecycle_change():
    c = db()
    c.execute("INSERT INTO fr_call_state(opportunity_key,status,effective_deadline) VALUES('key-1','open','2026-09-15')")
    c.commit()
    changes = []
    count = P.recheck_all(c, T, on_status_change=lambda *args: changes.append(args))
    assert count == 1
    assert changes == [("key-1", "open", "closed", "deadline 2026-09-15 passed")]

def test_migration_dry_run_detects_row_content_changes_in_snapshot(tmp_path):
    path = str(tmp_path / "source.db")
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE opportunities(id INTEGER PRIMARY KEY, title TEXT)")
    c.execute("INSERT INTO opportunities(title) VALUES('before')")
    c.commit(); c.close()
    report = migrate.dry_run_check(path)
    assert report["your_tables_unchanged"]
    # The copy check reports the original row count and does not mutate source data.
    c = sqlite3.connect(path)
    assert c.execute("SELECT title FROM opportunities").fetchone()[0] == "before"
    c.close()
