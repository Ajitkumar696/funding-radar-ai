# Funding page dataset and manual labelling guide

`funding_pages.csv` contains 11 **synthetic learning examples**. They are **not real training data** and must not be used to claim production performance. The provenance columns are empty for these synthetic rows.

## Supported labels

The collector's six categories are `individual_opportunity`, `programme_page`, `listing_page`, `homepage`, `guidance_page`, and `irrelevant`.

- `individual_opportunity`: one specific award, call, or application opportunity.
- `programme_page`: an umbrella programme describing its remit or multiple awards.
- `listing_page`: a directory/results page listing opportunities.
- `homepage`: the provider's main landing page.
- `guidance_page`: application instructions, eligibility rules, or advice.
- `irrelevant`: a page outside the funding-page categories.
- `needs_review`: uncertain or conflicting; it is never a training label.

## Manually edit the labeling queue

Open `labeling_queue.csv` in Excel, LibreOffice, or a text editor that preserves CSV. Fill in `manual_label` and `reviewer_notes` only; keep the header and record ID, provider, source URL, title, and description intact. Save it as UTF-8 CSV with the same filename. Use `needs_review` for uncertain cases and explain the issue in the notes.

The supported manual labels are `individual_opportunity`, `programme_page`, `listing_page`, `homepage`, `guidance_page`, and `irrelevant`. `needs_review` is also accepted in the queue but never enters training data. Existing `current_classification` values are unverified context only; never copy them as labels without independently reviewing the source page. The exporter leaves labels blank for new records and preserves existing manual labels and notes when exporting again.

## Collect and manually label real pages

For broader page-type collection, `09_collect_training_pages.py` accepts `--provider PROVIDER_ID`, `--max-pages N`, `--output PATH`, `--dry-run`, and `--preview` (the last two are mutually exclusive):

```powershell
# Fully offline: reads registry only, with no requests and no writes.
.\.venv\Scripts\python.exe ml/src/09_collect_training_pages.py --dry-run
# Bounded live preview; displays candidates and skip reasons, never writes CSV.
.\.venv\Scripts\python.exe ml/src/09_collect_training_pages.py --preview --provider IN-KL-KSUM --max-pages 5
# Normal bounded collection; fetches pages and writes collected_pages.csv.
.\.venv\Scripts\python.exe ml/src/09_collect_training_pages.py --provider IN-KL-KSUM --max-pages 5
```

It writes only `collected_pages.csv`; it never changes SQLite or invokes production discovery, Groq, or Telegram. Normal runs preserve existing `manual_label` and `reviewer_notes`, and leave new manual labels blank. `suggested_label` is advisory only; a human must inspect and approve a label before using the existing `08_import_labeled_data.py` workflow. The importer remains the only route into `funding_pages_real.csv`. Fetching uses verified registry entries, robots.txt, provider-domain checks, redirect restrictions, timeouts, HTML content restrictions, and response-size bounds. The page limit bounds requests. `pages_skipped` includes `access_failures`; canonical URL duplicates and duplicate extracted-text hashes are counted separately. Website structures vary, so discovery can miss relevant pages and may need provider-specific adapters.

1. Run `python ml/src/07_export_labeling_data.py`. It reads the existing SQLite database through `mode=ro` and exports source-page records to `labeling_queue.csv`. It does not initialize the schema or write to the database.
2. Treat `current_classification` as unverified context, never as a correct label. Inspect the actual source page yourself. Do not bypass `robots.txt`, access controls, site terms, or authentication.
3. In `manual_label`, select one of the six page categories above or `needs_review`. For an approved label, also enter `reviewer_id` and an ISO-8601 `reviewed_at_utc` timestamp with timezone offset. These record review provenance but are not cryptographic identity verification. Add reviewer notes where needed. Preserve `record_id`, `provider`, `source_url`, title, and page description; add reviewed page text when the stored description is missing or inadequate.
4. Have a second reviewer check ambiguous labels. Keep provenance and record collection/review dates in notes or an accompanying source log. Avoid exact and near duplicates and prefer provider-separated evaluation.
5. Save the reviewed queue as CSV with its headers intact, then run `python ml/src/08_import_labeled_data.py`. Blank, `needs_review`, and rows without reviewer identity plus timezone-aware review timestamp are skipped. Approved rows require a valid absolute HTTP(S) source URL, nonblank text, provider, and record ID. Duplicate canonical URLs and conflicting duplicate records are rejected; exact reimports are skipped. Existing real training rows are never silently replaced. Legacy real rows without review metadata remain quarantined from training.
6. Approved examples are stored in `funding_pages_real.csv`, separate from `funding_pages.csv`. Synthetic rows must never be copied into the real dataset. When appending to a legacy real-data CSV, the importer upgrades its header atomically while preserving old rows and leaves their missing review metadata blank.

There are currently six exported database records with blank manual labels. No real training data exists until a human completes review and import. The existing database classifications are not labels supplied by a reviewer.
