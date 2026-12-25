# PaperSpec

Turn any academic paper link, DOI, ArXiv ID, or title query into a grounded **Paper Intelligence Card** with **Citation Lineage & "Superseded By" Radar**, **Open-Access PDF Full-Text Extraction**, and a **Side-by-Side Literature Comparison Matrix**.

PaperSpec separates deterministic academic-graph data (OpenAlex, Crossref, ArXiv, OpenReview, Semantic Scholar) from LLM synthesis (`google-genai` + Pydantic JSON Schema) so citation counts, venues, authors, and impact scores are never hallucinated.

---

## Features

- **Title/Keyword Search & Smart URL Resolver** (`app/search.py`, `app/resolver.py`):
  - Debounced title/keyword search (`GET /api/search`) across **OpenAlex** with automatic **Semantic Scholar** and **ArXiv Atom + Crossref** fallbacks (5-minute in-memory TTL cache).
  - Canonical resolution for ArXiv (`/abs/`, `/pdf/`, `/html/`, `arXiv:` prefix), DOIs (including `10.48550/arXiv.*`), OpenReview (`forum?id=`), PubMed, ACL Anthology, Semantic Scholar URLs, and ScienceDirect `/pii/` URLs (via Crossref `alternative-id`).
  - Automatic SSRF-safe HTML `<meta name="citation_*">` extraction for unknown links, plus OpenAlex/Semantic Scholar API fallbacks when bot-protected publishers return `403`.
- **Ground-Truth Impact Metrics & Citation Velocity Chart** (`app/academic_graph.py`):
  - Reconstructs OpenAlex `abstract_inverted_index`, supplements missing abstracts from ArXiv/OpenReview/HTML meta/Semantic Scholar, and computes deterministic age-floored velocity (`max(0.5, age_years)`), FWCI, impact score (`0–100`), and tier (`Early Preprint`, `Emerging`, `High-Impact`, `Seminal`).
  - Visualizes `counts_by_year` in an interactive SVG bar + trendline chart.
- **Interactive 3-Column Lineage Graph & "Superseded By" Radar** (`app/lineage.py`):
  - Batch-fetches up to 40 outgoing `referenced_works` (`ids.openalex`), filters survey/review noise when primary works exist, and selects foundational ancestors.
  - Queries both top-cited and recent citing works (`cites:<id>`) to flag `potential_superseder` papers (`none` / `active_followups` / `likely_superseded`), with a `same_topic_recent` cold-start fallback for 0-citation preprints.
  - Renders a 3-column SVG connector graph with 1-click node pivoting and `← Back` navigation history.
- **Open-Access PDF Full-Text Deep Extraction** (`app/fulltext.py`):
  - Downloads open-access PDFs safely (preferring `best_oa_location.pdf_url` / `arxiv.org/pdf/<id>.pdf` and upgrading HTML landing pages via `<meta name="citation_pdf_url">`).
  - Extracts up to 14 pages / 28,000 characters with PyMuPDF (`fitz`) and runs `DeepExtraction` via Gemini to surface **Datasets & Benchmarks**, **Hyperparameters & Setup**, **Quantitative Results**, **Limitations & Caveats**, and **Reproducibility Notes**.
- **Compare Matrix & 1-Click Exports** (`app/analyzer.py`, `app/static/app.js`):
  - Select 2–4 papers from the Paper Library sidebar for a side-by-side comparison matrix and optional Gemini tradeoff synthesis (`POST /api/compare`).
  - 1-click **Copy BibTeX**, **Download `.bib`**, **Copy Markdown Brief**, and **Raw JSON** inspector.
- **Cloud & Local PostgreSQL Cache** (`app/db.py`):
  - Persists `papers` and `paper_aliases` (`24h` freshness TTL) using `psycopg_pool`, auto-creates/migrates tables on startup, appends `sslmode=require` for non-local cloud URLs, and falls back to in-memory storage if `DATABASE_URL` is unset or unreachable.

---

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

---

## Quickstart (Local)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Add GEMINI_API_KEY (and optional DATABASE_URL) to .env
.venv/bin/uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/`.

### PostgreSQL Setup Options

PaperSpec works immediately **without** PostgreSQL (in-memory mode when `DATABASE_URL` is empty or unreachable), or with any of these options:

1. **Local Ubuntu PostgreSQL (Passwordless Unix Socket `peer` Auth):**
   ```bash
   sudo -u postgres createuser -s "$USER"
   createdb paperspec
   ```
   Set in `.env`:
   ```env
   DATABASE_URL=postgresql:///paperspec
   ```
2. **Local Docker PostgreSQL (Passwordless, Loopback-Only on Port `5433`):**
   ```bash
   docker compose up -d db
   ```
   Set in `.env`:
   ```env
   DATABASE_URL=postgresql://postgres@localhost:5433/paperspec
   ```
3. **Cloud PostgreSQL (Neon, Supabase, Railway, Render):**
   Set `DATABASE_URL` to your connection string (`sslmode=require` is automatically appended for non-local hosts if omitted).

---

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DATABASE_URL` | `""` | PostgreSQL connection string (`postgresql://...` or `postgresql:///paperspec`). Empty enables in-memory fallback. |
| `GEMINI_API_KEY` | `""` | Google Gemini API key (`GOOGLE_API_KEY` is also accepted). If unset, returns verified metadata/lineage (`partial_no_llm`). |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model used for structured JSON extraction, PDF deep extraction, and comparison synthesis. |
| `CACHE_TTL_HOURS` | `24` | Freshness window in hours before a cached `PaperCard` is re-fetched from upstream APIs. |
| `HTTP_USER_AGENT` | `PaperSpec/0.1 (Academic Intelligence Card Resolver)` | User-Agent header sent to academic APIs and HTML/PDF fetches. |

---

## API Reference

| Method & Path | Description |
| :--- | :--- |
| `GET /` | Serves the single-page research workspace UI. |
| `GET /health` | Returns `{"status": "ok", "postgres_connected": bool, "db_fallback_reason": str\|null, "gemini_configured": bool}`. |
| `GET /api/search?q=...&limit=7` | Searches papers by title or keyword (`q` length `2–200`, `limit` `1–12`). |
| `POST /api/analyze` | Body: `{"url": "...", "force_refresh": false}`. Resolves paper URL/ID and returns a `PaperCard`. |
| `GET /api/papers?limit=25` | Lists recent cached `PaperSummary` records ordered by `updated_at DESC`. |
| `GET /api/papers/{paper_id}` | Fetches a cached `PaperCard` by canonical `paper_id` (e.g., `arxiv:1706.03762`). |
| `POST /api/papers/{paper_id}/deep-analyze?force=false` | Downloads the open-access PDF, extracts text with PyMuPDF, and persists `deep_analysis`. |
| `POST /api/compare` | Body: `{"paper_ids": ["id1", "id2"]}` (2–4 cached IDs). Returns `CompareResponse` with matrix cards and Gemini synthesis. |

Example `POST /api/analyze`:
```bash
curl -s -X POST http://127.0.0.1:8000/api/analyze \
  -H "Content-Type: application/json" \
  -d '{"url": "https://arxiv.org/abs/1706.03762"}'
```

---

## Security & Resilience

- **SSRF Guard (`app/ssrf.py`):** Restricts schemes to `http`/`https`, rejects embedded URL credentials, resolves DNS and blocks loopback/private/CGNAT/link-local/ULA CIDRs, validates every manual redirect hop (max `4`), and caps responses (`2 MB` HTML, `15 MB` PDF).
- **Graceful Degradation:** Missing or timed-out Gemini calls (`12s` abstract / `14s` compare / `20s` PDF) never block returning verified metadata and citation lineage; unreachable PostgreSQL falls back cleanly to in-memory storage after `5s`.

---

## Project Structure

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
└── requirements.txt
```

---

## Running Tests

```bash
.venv/bin/pytest -v
node --check app/static/app.js
```

## Cloud Deployment (Zero-DB Default on Render / HF Spaces / Railway)

No external database is required for a live portfolio demo — leave `DATABASE_URL` unset and PaperSpec runs cleanly in bounded in-memory mode (`200` recent papers per instance).

### Option A: Render (using `render.yaml` + `Dockerfile`)
1. Push this repository to GitHub.
2. In Render, choose **New + → Blueprint** (or **Web Service → Docker**) and select your repo.
3. Set `GEMINI_API_KEY` in the Render dashboard (no `DATABASE_URL` needed).
4. Link your live Render URL on your GitHub portfolio page (`username.github.io`).

### Option B: Persistent Cloud PostgreSQL (Optional)
1. Provision a managed PostgreSQL database (Neon, Supabase, Railway, or RDS) and set `DATABASE_URL` — `papers` and `paper_aliases` tables are created automatically on startup (`sslmode=require` is added for non-local hosts).
