"""Programme seed from the AviQ Labs compendium (Sept 2026). Verify on portals.
typical_open_months are ESTIMATES. Seeding never overwrites existing rows unless refresh=True,
and never touches rows with user_locked=1."""
P = [
 ("birac_big","BIRAC BIG","BIRAC","grant",50,"poc","startup,incubated","age<=5y;no_prior_big;incubated_or_lab","biannual","1,7","https://birac.nic.in"),
 ("birac_gc","Grand Challenges India","BIRAC","grant",200,"pilot","startup,academia,ngo","consortium_ok","rolling_calls","10,11,12","https://birac.nic.in"),
 ("birac_sbiri","BIRAC SBIRI","BIRAC","grant",50,"prototype","company_rnd","in_house_rnd","periodic","","https://birac.nic.in"),
 ("anrf_arg","ANRF ARG","ANRF","grant",None,"research","faculty","host_institution_required;no_private_lead","annual","5,6","https://anrfonline.in"),
 ("anrf_pmecrg","ANRF PM-ECRG","ANRF","grant",None,"research","early_career_faculty","host_institution_required","annual","","https://anrfonline.in"),
 ("anrf_catalytic","ANRF Catalytic Partnership","ANRF","grant",None,"translation","academia+industry","industry_partner_ok","annual","4","https://anrfonline.in"),
 ("rdi_fund","RDI Fund (via TDB/BIRAC)","ANRF","loan_equity",None,"trl4+","company","not_a_grant;cofund_50pct","rolling","","https://rdifund.anrf.gov.in"),
 ("sisfs","Startup India Seed Fund","DPIIT","grant_equity",50,"poc_to_market","dpiit_startup","via_incubator;llp_grant_only_20lakh","annual","2,3","https://seedfund.startupindia.gov.in"),
 ("nidhi_prayas","NIDHI-PRAYAS 2.0","DST","grant",40,"prototype","individual,startup","no_software;cap_40lakh_public;not_with_eir","rolling","","https://nidhi-prayas.org"),
 ("elevate","Karnataka ELEVATE","KITS","grant",50,"poc_to_scale","karnataka_startup","non_dilutive;turnover<100cr;age<=10y","annual","4,5,6","https://missionstartupkarnataka.org"),
 ("meity_genesis","MeitY GENESIS","MeitY","grant_match",40,"prototype","dpiit_startup_tier2_3","mvp_required","periodic","","https://meitystartuphub.in"),
 ("meity_tide2","MeitY TIDE 2.0","MeitY","grant",7,"prototype","first_gen_entrepreneur","via_tide_incubator","periodic","","https://meitystartuphub.in"),
 ("rkvy_raftaar","RKVY-RAFTAAR Agri","MoA","grant",25,"idea_to_mvp","dpiit_startup","via_rabi;excludes_other_grants;15pct_own","cohort","2,3","https://icar.org.in"),
 ("naavic","NaaViC NEO/NEST","ICAR-NIVEDI","grant",25,"idea_to_mvp","startup","animal_health_agri","cohort","","https://naavic.org"),
 ("igstc_2plus2","IGSTC 2+2","DST/BMBF","grant",350,"collab","academia+industry_both_countries","foreign_counterpart_required","annual","2,3","https://igstc.org"),
 ("cefipra","CEFIPRA","DST/France","grant",None,"collab","paired_groups","foreign_counterpart_required","annual","","https://cefipra.org"),
 ("india_alliance","DBT/Wellcome India Alliance","India Alliance","fellowship",None,"career","researcher","host_institution_required","annual","1,2,3","https://indiaalliance.org"),
 ("icmr_ext","ICMR Extramural","ICMR","grant",None,"research","faculty","host_institution_required","periodic","8,9","https://main.icmr.nic.in"),
 ("icar_nasf","ICAR NASF","ICAR","grant",None,"research","sau,icar","host_institution_required","periodic","8,9","https://icar.org.in"),
 ("vgst","VGST Karnataka","VGST","grant",None,"research","karnataka_faculty","state_restricted","periodic","","https://vgst.in"),
 ("gsbtm_rss","GSBTM Research Support","GSBTM","grant",None,"research","gujarat_institutions","state_restricted","periodic","","https://btm.gujarat.gov.in"),
]

COLS = "id,name,agency,instrument,ceiling_lakh,stage,applicants,flags,recurrence,typical_open_months,portal_url,verification_status"

# The adapter's compendium explicitly requires portal verification. The current
# Funding Radar registry verifies providers, not these programme details, so no
# mapping is eligible for automatic seeding until a maintainer verifies it.
VERIFIED_IDS: frozenset[str] = frozenset()

def seed(con, refresh=False):
    rows = [(*row, "verified") for row in P if row[0] in VERIFIED_IDS]
    if not rows:
        return 0
    q = f"INSERT INTO fr_programme({COLS}) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
    if refresh:
        sets = ",".join(f"{c}=excluded.{c}" for c in COLS.split(",")[1:])
        q += f" ON CONFLICT(id) DO UPDATE SET {sets} WHERE fr_programme.user_locked=0"
    else:
        q += " ON CONFLICT(id) DO NOTHING"
    con.executemany(q, rows); con.commit()
    return len(rows)
