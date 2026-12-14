"""Two hooks for your EXISTING pipeline. Writes only fr_* tables; returns a record for YOUR upsert/ChangeTracker."""
from datetime import date, datetime
try:
    from . import status as S, classify as C, extract as X, usage as U, robots as R
    from .provider_meta import match_programme, provider_matches, allowed_hosts_for
except ImportError:  # compatibility with the adapter's original flat imports
    import status as S, classify as C, extract as X, usage as U, robots as R
    from provider_meta import match_programme, provider_matches, allowed_hosts_for

def queue(con, url, reason, provider=None):
    con.execute("""
        INSERT INTO fr_review_queue(url,reason,provider)
        VALUES(?,?,?)
        ON CONFLICT(url,reason) DO NOTHING
    """, (url, reason, provider))
    con.commit()

def preflight(con, gate, provider, listing_url, url, extra_hosts=()):
    """HOOK 1: call before fetching ANY discovered URL. Returns True only if fetching is allowed."""
    hosts = tuple(extra_hosts) + allowed_hosts_for(provider)      # provider_meta allow-list is now honoured
    decision, why = R.preflight(gate, url, listing_url, hosts)
    if decision == "allow": return True
    queue(con, url, f"preflight_{decision}:{why}", provider); return False

def process_page(con, *, provider, url, title, text, canonical_key, llm, run_id="run", model="groq", today=None,
                 on_status_change=None, allow_unmapped_programme=False, trusted_api_record=False):
    """HOOK 2: after fetching. Returns dict|None. dict is for your existing opportunity upsert."""
    today = today or date.today()
    cls = C.classify(title, text)
    if cls.kind != "individual_call" and not trusted_api_record:
        return {"skipped": True, "page_kind": cls.kind, "reason": cls.reason}   # programme/guidance never hit the LLM

    cb = lambda p, c, m, o: U.record_usage(con, run_id=run_id, provider=provider, url=url,
                                           model=model, prompt=p, completion=c, meta=m, outcome=o)
    rec, err = X.extract_call(llm, text, on_usage=cb)
    if rec is None:
        if err != "not_a_call": queue(con, url, err or "extract_failed", provider)
        return {"skipped": True, "page_kind": "individual_call", "reason": err}

    ok, why_id = provider_matches(provider, rec.get("agency"), rec["title"], text)
    if not ok:
        rec["needs_review"] = 1; queue(con, url, f"provider_check:{why_id}", provider)
    st = S.resolve(rec.get("deadline"), rec.get("open_date"), text, today)
    rec["effective_deadline_quote"] = S.effective_date_quote(text, st.effective_deadline)
    pid, pwhy = match_programme(provider, rec["title"], text)
    if pid:
        verified = con.execute("SELECT 1 FROM fr_programme WHERE id=? AND verification_status='verified'", (pid,)).fetchone()
        if not verified:
            pid, pwhy = None, "programme_mapping_unverified"
    if pwhy.startswith("ambiguous"):
        rec["needs_review"] = 1; queue(con, url, f"programme_{pwhy}", provider)
    elif pwhy in {"no rule matched", "programme_mapping_unverified"} and not allow_unmapped_programme:
        # Unknown programme mapping is not silently treated as verified. A human can approve it.
        rec["needs_review"] = 1; queue(con, url, "programme_unmatched", provider)
    if st.uncertain:                                # extension wording without a confident revised date
        rec["needs_review"] = 1; queue(con, url, "extension_date_uncertain", provider)
    notify_ok = (not rec["needs_review"]) and st.status in ("open", "upcoming", "rolling")

    con.execute("""INSERT INTO fr_call_state(opportunity_key,provider,programme_id,page_kind,status,status_reason,
                   effective_deadline,last_verified_at,needs_review) VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(opportunity_key) DO UPDATE SET provider=excluded.provider,programme_id=excluded.programme_id,
                   status=excluded.status,status_reason=excluded.status_reason,effective_deadline=excluded.effective_deadline,
                   last_verified_at=excluded.last_verified_at,needs_review=excluded.needs_review""",
                (canonical_key, provider, pid, "individual_call", st.status, st.reason, st.effective_deadline,
                 datetime.now().isoformat(timespec="seconds"), rec["needs_review"]))
    for f in X.FIELDS:
        value = rec.get(f)
        quote = rec.get(f + "_quote")
        if value and quote:
            con.execute("""
                INSERT INTO fr_evidence(opportunity_key,field,value,quote)
                VALUES(?,?,?,?)
                ON CONFLICT(opportunity_key,field) DO UPDATE
                SET value=excluded.value, quote=excluded.quote
            """, (canonical_key, f, value, quote))
    if st.effective_deadline and rec.get("effective_deadline_quote"):
        con.execute("""INSERT INTO fr_evidence(opportunity_key,field,value,quote) VALUES(?,?,?,?)
                       ON CONFLICT(opportunity_key,field) DO UPDATE SET value=excluded.value,quote=excluded.quote""",
                    (canonical_key, "effective_deadline", st.effective_deadline,
                     rec["effective_deadline_quote"]))
    con.commit()
    return {**rec, "skipped": False, "page_kind": "individual_call", "status": st.status, "status_reason": st.reason,
            "effective_deadline": st.effective_deadline, "programme_id": pid, "programme_match": pwhy, "notify_ok": notify_ok}

def recheck_all(con, today=None, on_status_change=None):
    """Recheck dates. Supply on_status_change(key, old, new, reason) to mirror changes
    into the EXISTING opportunity table/ChangeTracker in the caller's transaction.
    Without a callback this updates adapter state only and must not be treated as the
    application's authoritative lifecycle/event history.
    """
    today, n = today or date.today(), 0
    rows = con.execute("SELECT opportunity_key,status,effective_deadline FROM fr_call_state").fetchall()
    for r in rows:
        new, why = S.recheck_by_date(r[1], r[2], today)
        if why:
            if on_status_change:
                on_status_change(r[0], r[1], new, why)
            con.execute("UPDATE fr_call_state SET status=?,status_reason=?,last_verified_at=? WHERE opportunity_key=?",
                        (new, why, datetime.now().isoformat(timespec="seconds"), r[0]))
            n += 1
    con.commit(); return n

def expected_windows(con, today=None):
    """ESTIMATES, not confirmed opportunities. Show with that label in the UI."""
    today = today or date.today()
    live = {r[0] for r in con.execute("SELECT programme_id FROM fr_call_state WHERE status IN ('open','upcoming','rolling') AND programme_id IS NOT NULL")}
    out = []
    for p in con.execute("SELECT id,name,typical_open_months,portal_url FROM fr_programme WHERE verification_status='verified'"):
        ms = sorted(int(m) for m in (p[2] or "").split(",") if m)
        if p[0] in live or not ms: continue
        nxt = next((m for m in ms if m > today.month), None)
        out.append({"programme": p[1], "kind": "estimate", "label": "Estimated window (unconfirmed)",
                    "expected_month": date(today.year + (nxt is None), nxt or ms[0], 1).isoformat()[:7], "portal": p[3]})
    return out
