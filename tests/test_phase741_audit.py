from services.phase741_audit import SOURCE_FACTS, audit_record, classify_record


def record(record_id, title, agency, url, summary=None, deadline=None):
    return {"id": record_id, "title": title, "source_agency": agency,
            "official_source_url": url, "summary": summary,
            "announced_date": None, "deadline": deadline}


def test_classifies_listing_programme_and_individual_pages():
    anrf = record(1, "Prime Minister Early Career Research Grant", "ANRF", "https://anrf.gov.in/")
    birac = record(3, "Biotechnology Ignition Grant Scheme (BIG)", "Biotechnology Industry Research Assistance Council",
                   "https://www.birac.nic.in/big.php")
    csir = record(4, "Call For Proposals on India-EU TTC Call for RECYCLING OF EV BATTERIES",
                  "Council of Scientific and Industrial Research",
                  "https://www.csir.res.in/en/News/Call-for-proposals/Announcements/call-proposals-india-eu-ttc-call-recycling-ev-batteries-last")
    assert classify_record(anrf, SOURCE_FACTS[anrf["official_source_url"]]) == "Listing/index page"
    assert classify_record(birac, SOURCE_FACTS[birac["official_source_url"]]) == "Funding programme/category page"
    assert classify_record(csir, SOURCE_FACTS[csir["official_source_url"]]) == "Individual funding opportunity"


def test_missing_call_status_and_deadline_are_unknown_or_unverified():
    url = "https://www.birac.nic.in/big.php"
    audited = audit_record(record(3, "Biotechnology Ignition Grant Scheme (BIG)",
                                  "Biotechnology Industry Research Assistance Council", url),
                          {"source_provider_id": "IN-NAT-BIRAC",
                           "title_evidence_url": url})
    assert audited["fields"]["funding_amount"]["status"] == "unknown"
    assert audited["fields"]["application_deadline"]["status"] == "unknown"
    assert audited["fields"]["status"]["status"] == "unknown"


def test_source_deadline_without_stored_evidence_is_unverified():
    url = "https://www.csir.res.in/en/News/Call-for-proposals/Announcements/call-proposals-india-eu-ttc-call-recycling-ev-batteries-last"
    audited = audit_record(record(4, "Call For Proposals on India-EU TTC Call for RECYCLING OF EV BATTERIES",
                                  "Council of Scientific and Industrial Research", url),
                          {"source_provider_id": "IN-NAT-CSIR",
                           "title_evidence_url": url})
    assert audited["fields"]["application_deadline"]["status"] == "unverified"
    assert audited["fields"]["application_deadline"]["source_value"] == "15 September 2026 17:00 IST"
