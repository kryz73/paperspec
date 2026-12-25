# PaperSpec

PaperSpec turns a paper URL, DOI, arXiv ID, or title query into a structured summary card with citation lineage, open-access PDF extraction, and side-by-side paper comparison.

Bibliographic metadata, citation counts, and yearly citation history come from OpenAlex, Crossref, arXiv, OpenReview, and Semantic Scholar. Gemini (`google-genai`) only synthesizes summaries, methodology, takeaways, and comparisons from those retrieved records using Pydantic JSON schemas.

## Features

### Search and URL resolution
Type a title or keyword into the search bar (`GET /api/search`) to query OpenAlex, with automatic fallback to Semantic Scholar and arXiv/Crossref when rate-limited, cached in memory for 5 minutes. Direct links resolve across arXiv (`/abs/`, `/pdf/`, `/html/`, `arXiv:` prefix), DOIs (including `10.48550/arXiv.*`), OpenReview (`forum?id=`), PubMed, ACL Anthology, Semantic Scholar, and ScienceDirect `/pii/` URLs (via Crossref `alternative-id`).

For unrecognized links, PaperSpec fetches the page through an SSRF-checked HTTP client to read `<meta name="citation_*">` tags. If a publisher blocks HTML requests with HTTP 403, it falls back to OpenAlex and Semantic Scholar URL lookups.

### Impact metrics and citation trajectory
OpenAlex `abstract_inverted_index` payloads are reconstructed into plain text, with missing abstracts supplemented from arXiv, OpenReview, HTML meta tags, or Semantic Scholar. Citation velocity uses a 0.5-year age floor (`max(0.5, age_years)`), combined with FWCI and total citations to assign a deterministic score (0 to 100) and tier (`Early Preprint`, `Emerging`, `High-Impact`, or `Seminal`). Yearly `counts_by_year` data renders as an SVG bar and trendline chart.

### Citation lineage and superseded-by detection
PaperSpec fetches up to 40 outgoing `referenced_works` in one batched OpenAlex query, filters out survey and review papers when enough primary works exist, and displays foundational ancestors alongside recent citing follow-ups (`cites:<id>`). Follow-ups with high citation velocity or replacement cues in their titles are flagged as `potential_superseder`, shifting the paper status between `none`, `active_followups`, and `likely_superseded`. Zero-citation preprints fall back to recent works in the same primary OpenAlex topic (`same_topic_recent`).

In the Lineage Graph tab, ancestor, focal, and follow-up cards connect via SVG curves, and clicking any node loads that paper in place with a back-navigation history button.

### Open-access PDF extraction
When an open-access PDF is available (`best_oa_location.pdf_url`, `arxiv.org/pdf/<id>.pdf`, or an HTML landing page containing `citation_pdf_url`), `POST /api/papers/{paper_id}/deep-analyze` downloads the PDF, extracts up to 14 pages (28,000 characters) with PyMuPDF (`fitz`), and runs Gemini structured extraction for datasets, hyperparameters, quantitative results, stated limitations, and reproducibility notes.

### Comparison matrix and exports
Checking 2 to 4 papers in the sidebar opens a side-by-side matrix (`POST /api/compare`) comparing impact metrics, superseded status, methodology, findings, extracted datasets, and limitations, with optional Gemini tradeoff synthesis. Individual cards support one-click BibTeX copy, `.bib` download, Markdown brief copy, and raw JSON inspection.

### Storage and caching
When `DATABASE_URL` is configured, resolved cards, deep PDF extractions, and URL aliases persist in PostgreSQL (`papers` and `paper_aliases`, 24-hour TTL) with automatic table creation and `sslmode=require` for non-local hosts. Without a database, PaperSpec stores up to 200 recent papers in memory per process.

## Architecture

```text
Title Query / Any Paper URL
      │
      ├─► GET /api/search ──► OpenAlex -> Semantic Scholar -> ArXiv + Crossref
      │
      ▼
POST /api/analyze
  1. Smart Resolver (app/resolver.py + app/ssrf.py)
     └─ Canonical ID regexes, ScienceDirect PII -> Crossref, or SSRF-safe HTML meta
  2. Ground-Truth Metadata & Metrics (app/academic_graph.py)
     └─ OpenAlex -> ArXiv Atom / OpenReview v2 / HTML fallback
  3. Citation Lineage & Superseded-By Radar (app/lineage.py)
     └─ Batch referenced_works + citing works + same_topic_recent cold-start fallback
  4. Grounded Gemini Extraction (app/analyzer.py)
     └─ Pydantic response_json_schema + 12s timeout (degrades to partial_no_llm)
  5. PostgreSQL Cache (app/db.py) ──► PaperCard JSON + Web UI
```

## Quickstart

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Add GEMINI_API_KEY (and optional DATABASE_URL) to .env
.venv/bin/uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/`.

### PostgreSQL setup

PaperSpec runs in memory if `DATABASE_URL` is empty or unreachable. To persist cards in PostgreSQL, use one of these setups:

1. Local Ubuntu PostgreSQL with passwordless Unix socket peer auth:
   ```bash
   sudo -u postgres createuser -s "$USER"
   createdb paperspec
   ```
   ```env
   DATABASE_URL=postgresql:///paperspec
   ```
2. Local Docker PostgreSQL on port `5433`:
   ```bash
   docker compose up -d db
   ```
   ```env
   DATABASE_URL=postgresql://postgres@localhost:5433/paperspec
   ```
3. Managed PostgreSQL (Neon, Supabase, Railway, or RDS): set `DATABASE_URL` to your connection string (`sslmode=require` is added automatically for non-local hosts if missing).

## Environment variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DATABASE_URL` | `""` | PostgreSQL connection string (`postgresql://...` or `postgresql:///paperspec`). Empty uses in-memory storage. |
| `GEMINI_API_KEY` | `""` | Google Gemini API key (`GOOGLE_API_KEY` is also accepted). If unset, endpoints return verified metadata and lineage (`partial_no_llm`). |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model used for paper extraction, PDF deep extraction, and comparison synthesis. |
| `CACHE_TTL_HOURS` | `24` | Hours before a cached `PaperCard` is refreshed from upstream APIs. |
| `HTTP_USER_AGENT` | `PaperSpec/0.1 (Academic Intelligence Card Resolver)` | `User-Agent` header sent to academic APIs and HTML/PDF fetches. |

## API reference

| Method and path | Description |
| :--- | :--- |
| `GET /` | Serves the single-page web UI. |
| `GET /health` | Returns `{"status": "ok", "postgres_connected": bool, "db_fallback_reason": str\|null, "gemini_configured": bool}`. |
| `GET /api/search?q=...&limit=7` | Searches papers by title or keyword (`q` length 2 to 200, `limit` 1 to 12). |
| `POST /api/analyze` | Body: `{"url": "...", "force_refresh": false}`. Resolves a paper URL or ID and returns a `PaperCard`. |
| `GET /api/papers?limit=25` | Lists recent cached `PaperSummary` records ordered by `updated_at DESC`. |
| `GET /api/papers/{paper_id}` | Fetches a cached `PaperCard` by canonical `paper_id` (such as `arxiv:1706.03762`). |
| `POST /api/papers/{paper_id}/deep-analyze?force=false` | Downloads the open-access PDF, extracts text with PyMuPDF, and saves `deep_analysis`. |
| `POST /api/compare` | Body: `{"paper_ids": ["id1", "id2"]}` (2 to 4 cached IDs). Returns `CompareResponse` with paper cards and Gemini synthesis. |

Example `POST /api/analyze` request:

```bash
curl -s -X POST http://127.0.0.1:8000/api/analyze \
  -H "Content-Type: application/json" \
  -d '{"url": "https://arxiv.org/abs/1706.03762"}'
```

## Security and resilience

`app/ssrf.py` restricts HTML and PDF fetches to `http` and `https`, rejects embedded URL credentials, resolves DNS to block loopback, private, CGNAT, link-local, and ULA CIDRs, re-validates manual redirects up to 4 hops, and caps responses at 2 MB for HTML and 15 MB for PDFs.

Missing or timed-out Gemini calls (12s for abstract extraction, 14s for comparison, 20s for PDF extraction) still return verified metadata and citation lineage. Unreachable PostgreSQL connections time out after 5s and fall back to in-memory storage.

## Project structure

```text
paperspec/
├── app/
│   ├── academic_graph.py  # OpenAlex, ArXiv Atom, OpenReview v2, impact scoring
│   ├── analyzer.py        # Gemini structured JSON extraction & multi-paper comparison
│   ├── config.py          # Pydantic settings (.env)
│   ├── db.py              # PostgreSQL async pool + schema + in-memory fallback
│   ├── fulltext.py        # Open-access PDF download & PyMuPDF text extraction
│   ├── lineage.py         # Ancestor batching, superseder scoring, topic fallback
│   ├── main.py            # FastAPI routes & static UI serving
│   ├── resolver.py        # URL/ID normalization, Crossref PII, HTML meta fallback
│   ├── schemas.py         # Pydantic v2 request/response contracts
│   ├── search.py          # OpenAlex -> S2 -> ArXiv/Crossref title search
│   ├── service.py         # End-to-end analyze orchestration & cache TTL
│   ├── ssrf.py            # DNS/CIDR validation, redirect-safe HTML & PDF fetchers
│   └── static/            # Vanilla JS + Tailwind UI (index.html, app.js, styles.css)
├── tests/                 # Pytest unit & API test suite (respx-mocked upstream calls)
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── render.yaml
└── requirements.txt
```

## Running tests

```bash
.venv/bin/pytest -v
node --check app/static/app.js
```

## Docker and deployment

Build and run the container (in-memory mode by default, or pass `DATABASE_URL` for PostgreSQL):

```bash
docker build -t paperspec .
docker run -p 8000:8000 -e GEMINI_API_KEY="your-key" paperspec
```

A `render.yaml` Blueprint is included for single-container deployment on Render using `Dockerfile`, `GET /health`, and `GEMINI_API_KEY`.
