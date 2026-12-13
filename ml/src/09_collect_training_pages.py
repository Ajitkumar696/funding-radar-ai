"""Bounded official-page collector for human ML review; never trains or writes SQLite."""
import argparse, csv, hashlib, re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit, parse_qsl, urlencode, urlunsplit
import yaml
from bs4 import BeautifulSoup
from safe_fetcher import SafeFetcher, FetchDenied

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "config/provider_registry.yaml"
OUTPUT = ROOT / "ml/dataset/collected_pages.csv"
COLUMNS = ["record_id","provider","provider_name","source_url","title","text","content_hash","collected_at","suggested_label","manual_label","reviewer_notes","collection_status"]
TERMS = ("fund", "grant", "scheme", "fellowship", "programme", "program", "apply", "proposal", "call")
CATEGORIES = ("individual_opportunity", "programme_page", "listing_page", "homepage", "guidance_page", "irrelevant")

def suggest_label(title, url, text):
    """Conservative advisory heuristic; ambiguous evidence deliberately stays blank."""
    value=(title+" "+url+" "+text).lower(); path=urlsplit(url).path.lower()
    if not value.strip(): return ""
    if path in ("", "/") or "homepage" in title.lower(): return "homepage"
    if any(x in value for x in ("eligibility", "how to apply", "application guidelines", "guidance")): return "guidance_page"
    if any(x in value for x in ("all opportunities", "funding opportunities", "opportunity search", "calls for proposals")): return "listing_page"
    if any(x in value for x in ("programme", "program overview", "scheme overview")): return "programme_page"
    if any(x in value for x in ("applications close", "deadline", "apply by", "submit application")) and any(x in value for x in ("specific call", "apply now", "grant call", "applications are invited")): return "individual_opportunity"
    if any(x in value for x in TERMS): return ""
    if any(x in value for x in ("contact", "privacy policy", "about us", "careers", "cookie policy")): return "irrelevant"
    return ""

def canonical(url):
 p=urlsplit(url); q=sorted((k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith("utm_") and k.lower() not in {"fbclid","gclid"})
 return urlunsplit((p.scheme.lower(),p.netloc.lower(),p.path.rstrip("/") or "/",urlencode(q),""))

MAX_TEXT_CHARS = 20000
CHROME_SELECTOR = ("script,style,noscript,header,nav,footer,aside,[role=navigation],"
                   "[role=complementary],.sidebar,[class*=sidebar i],.navigation,"
                   ".navbar,.menu,#sidebar,#navigation,.breadcrumb,[class*=breadcrumb i],"
                   "[aria-label*=breadcrumb i]")

def extract_page_text(soup, max_chars=MAX_TEXT_CHARS, application_links=()):
 """Extract readable content and report truncation without changing the CSV schema."""
 selectors=("main", "article", '[role="main"]', "#content", "#main-content", ".main-content", ".content-area")
 def clean_text(container):
  fragment=BeautifulSoup(str(container),"html.parser")
  for node in fragment.select(CHROME_SELECTOR): node.decompose()
  # Keep semantic boundaries so lists and funding criteria remain readable.
  for node in fragment.select("h1,h2,h3,h4,h5,h6,p,li,tr,br"):
   node.insert_before("\n")
  return re.sub(r"[ \t\r\f\v]+", " ", fragment.get_text(" ",strip=True)).strip()
 for selector in selectors:
  containers=soup.select(selector)
  if containers:
   text=" ".join(filter(None,(clean_text(node) for node in containers)))
   if text: break
 else:
  text=""
 if not text:
  body=soup.body or soup
  text=clean_text(body)
 original_length=len(text)
 full_text=text
 if application_links:
  full_text += "\nApplication links:\n"+"\n".join(application_links)
 original_length=len(full_text)
 final_text=full_text[:max_chars]
 return {"text": final_text, "original_length": original_length,
         "final_length": len(final_text), "truncated": original_length>max_chars}

def collect(registry_path=REGISTRY, output_path=OUTPUT, provider_id=None, max_pages=20, dry_run=False, preview=False, fetcher=None):
 if max_pages < 1: raise ValueError("max_pages must be positive")
 registry=yaml.safe_load(Path(registry_path).read_text(encoding="utf-8")) or {}
 providers=[(group,p) for group,entries in registry.get("groups",{}).items() for p in (entries or []) if p.get("verification_status")=="verified" and p.get("official_homepage") and p.get("official_funding_page") and (not provider_id or p.get("provider_id")==provider_id)]
 rows=[]; seen_urls=set(); seen_hashes=set(); stats=dict(providers_inspected=0,pages_discovered=0,pages_collected=0,pages_skipped=0,duplicate_pages=0,duplicate_urls=0,duplicate_content=0,access_failures=0)
 if dry_run:
  print("Offline dry-run: no network or robots requests were made; no files were written.")
  stats["providers_inspected"]=len(providers)
  return stats
 fetcher=fetcher or SafeFetcher()
 for _,p in providers:
  stats["providers_inspected"]+=1; root=p["official_homepage"]; funding=p["official_funding_page"]; domains={urlsplit(root).hostname,urlsplit(funding).hostname}; todo=[root,funding]
  while todo and stats["pages_discovered"]<max_pages:
   url=todo.pop(0); key=canonical(url)
   if key in seen_urls: stats["duplicate_pages"]+=1; stats["duplicate_urls"]+=1; continue
   seen_urls.add(key); stats["pages_discovered"]+=1
   try: result=fetcher.fetch(url,domains)
   except FetchDenied as exc:
    stats["access_failures"]+=1; stats["pages_skipped"]+=1
    if preview: print(f"Skipped/access failure: provider={p['provider_id']} url={key} reason={exc}")
    continue
   soup=BeautifulSoup(result.html,"html.parser"); title=soup.title.get_text(" ",strip=True) if soup.title else ""
   app_links=[]
   for a in soup.find_all("a",href=True):
    label=re.sub(r"\s+"," ",a.get_text(" ",strip=True)).strip()
    target=urljoin(result.url,a["href"])
    if label and urlsplit(target).hostname in domains and any(term in (label+" "+target).lower() for term in ("apply","application","submit","proposal")):
     item=f"{label}: {target}"
     if item not in app_links: app_links.append(item)
   extracted=extract_page_text(soup, application_links=app_links); text=extracted["text"]
   if len(text)<40:
    stats["pages_skipped"]+=1
    if preview: print(f"Skipped: provider={p['provider_id']} url={key} reason=insufficient_text text_length={len(text)}")
    continue
   digest=hashlib.sha256(text.encode()).hexdigest()
   if digest in seen_hashes:
    stats["duplicate_pages"]+=1; stats["duplicate_content"]+=1
    if preview: print(f"Duplicate content: provider={p['provider_id']} url={key}")
    continue
   seen_hashes.add(digest)
   if any(urlsplit(urljoin(result.url,a.get("href"))).hostname in domains for a in soup.find_all("a",href=True)):
    for a in soup.find_all("a",href=True):
     target=urljoin(result.url,a["href"]); label=(a.get_text(" ",strip=True)+" "+target).lower()
     if urlsplit(target).hostname in domains and any(t in label for t in TERMS) and len(todo)<max_pages: todo.append(target)
   row={"record_id":hashlib.sha256((p["provider_id"]+key).encode()).hexdigest()[:20],"provider":p["provider_id"],"provider_name":p["provider_name"],"source_url":key,"title":title,"text":text,"content_hash":digest,"collected_at":datetime.now(timezone.utc).isoformat(),"suggested_label":suggest_label(title,key,text),"manual_label":"","reviewer_notes":"","collection_status":"awaiting_review"}
   rows.append(row); stats["pages_collected"]+=1
   if preview: print(f"Candidate provider={row['provider']} title={row['title']} url={row['source_url']} text_length={len(text)} extracted_length={extracted['original_length']} final_length={extracted['final_length']} truncated={extracted['truncated']} suggested_label={row['suggested_label'] or '(blank)'} excerpt={text[:240]}")
 if not preview:
  path=Path(output_path); path.parent.mkdir(parents=True,exist_ok=True); old={}
  if path.exists():
   with path.open(encoding="utf-8-sig",newline="") as f: old={r["record_id"]:r for r in csv.DictReader(f)}
  for r in rows:
   prev=old.get(r["record_id"],{}); r["manual_label"]=prev.get("manual_label",""); r["reviewer_notes"]=prev.get("reviewer_notes","")
  merged={**old,**{r["record_id"]:r for r in rows}}
  with path.open("w",encoding="utf-8",newline="") as f: w=csv.DictWriter(f,fieldnames=COLUMNS); w.writeheader(); w.writerows(merged.values())
 if preview: print("PREVIEW: live websites were accessed; no CSV files were written.")
 print(stats); print("Pages awaiting human review:",stats["pages_collected"]); return stats

if __name__=="__main__":
 ap=argparse.ArgumentParser(); ap.add_argument("--provider"); ap.add_argument("--max-pages",type=int,default=20); ap.add_argument("--output",type=Path,default=OUTPUT); modes=ap.add_mutually_exclusive_group(); modes.add_argument("--dry-run",action="store_true"); modes.add_argument("--preview",action="store_true"); a=ap.parse_args(); collect(provider_id=a.provider,max_pages=a.max_pages,output_path=a.output,dry_run=a.dry_run,preview=a.preview)
