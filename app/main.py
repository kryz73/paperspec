"""FastAPI entry point serving PaperSpec API endpoints and the static web UI."""

from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote
import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.analyzer import compare_papers_with_gemini
from app.config import get_settings
from app.db import PaperRepository
from app.fulltext import run_deep_pdf_analysis
from app.schemas import (
    AnalyzeRequest,
    CompareRequest,
    CompareResponse,
    PaperCard,
    PaperSummary,
    SearchResultItem,
)
from app.search import search_openalex_papers
from app.service import analyze_paper_url
from app.ssrf import UnsafeURLError

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize shared HTTP client and PostgreSQL repository."""
    settings = get_settings()
    repo = PaperRepository(settings.database_url)
    await repo.init()
    http_client = httpx.AsyncClient()

    app.state.repo = repo
    app.state.http_client = http_client
    try:
        yield
    finally:
        await http_client.aclose()
        await repo.close()


app = FastAPI(
    title="PaperSpec",
    description="Academic API Resolver, Citation Lineage & Superseded-By Radar, Full-Text PDF Analysis, and Literature Matrix",
    version="0.2.0",
    lifespan=lifespan,
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def serve_index():
    """Serve single-page frontend."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
async def health(request: Request) -> dict:
    """Readiness & storage mode probe."""
    repo: PaperRepository = request.app.state.repo
    return {
        "status": "ok",
        "postgres_connected": repo.using_postgres,
        "db_fallback_reason": repo.db_error,
        "gemini_configured": bool(get_settings().effective_gemini_key),
    }


@app.get("/api/search", response_model=list[SearchResultItem])
async def search_endpoint(
    request: Request,
    q: str = Query(min_length=2, max_length=200),
    limit: int = Query(default=7, ge=1, le=12),
) -> list[SearchResultItem]:
    """Search OpenAlex by paper title or keyword."""
    http_client: httpx.AsyncClient = request.app.state.http_client
    settings = get_settings()
    try:
        return await search_openalex_papers(
            q, client=http_client, user_agent=settings.http_user_agent, limit=limit
        )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"OpenAlex search error: {exc}") from exc


@app.post("/api/analyze", response_model=PaperCard)
async def analyze_endpoint(payload: AnalyzeRequest, request: Request) -> PaperCard:
    """Resolve any academic paper URL and return a strict PaperCard JSON payload."""
    repo: PaperRepository = request.app.state.repo
    http_client: httpx.AsyncClient = request.app.state.http_client

    try:
        return await analyze_paper_url(
            payload.url,
            repo=repo,
            http_client=http_client,
            force_refresh=payload.force_refresh,
        )
    except UnsafeURLError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Upstream fetch error: {exc}") from exc


@app.post("/api/papers/{paper_id:path}/deep-analyze", response_model=PaperCard)
async def deep_analyze_endpoint(
    paper_id: str,
    request: Request,
    force: bool = Query(default=False),
) -> PaperCard:
    """Download open-access PDF, extract full text via PyMuPDF, and persist DeepAnalysis."""
    repo: PaperRepository = request.app.state.repo
    http_client: httpx.AsyncClient = request.app.state.http_client
    settings = get_settings()
    decoded_id = unquote(paper_id)

    card = await repo.get_by_id(decoded_id)
    if not card:
        raise HTTPException(status_code=404, detail=f"Paper not found in cache: {decoded_id}")

    if card.deep_analysis is not None and not force:
        return card

    try:
        deep = await run_deep_pdf_analysis(
            card, client=http_client, user_agent=settings.http_user_agent
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except UnsafeURLError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch open-access PDF: {exc}") from exc

    updated = await repo.update_deep_analysis(decoded_id, deep)
    if not updated:
        raise HTTPException(status_code=404, detail=f"Paper not found in cache: {decoded_id}")
    return updated


@app.post("/api/compare", response_model=CompareResponse)
async def compare_endpoint(payload: CompareRequest, request: Request) -> CompareResponse:
    """Compare 2-4 cached PaperCards side by side with optional Gemini tradeoff synthesis."""
    repo: PaperRepository = request.app.state.repo
    deduped_ids = list(dict.fromkeys(payload.paper_ids))
    if len(deduped_ids) < 2:
        raise HTTPException(status_code=400, detail="Select at least 2 distinct papers to compare.")

    cards = await repo.get_many_by_ids(deduped_ids)
    if len(cards) < 2:
        raise HTTPException(
            status_code=404,
            detail="At least 2 selected papers must be in the session/database cache.",
        )

    synthesis, model_used = await compare_papers_with_gemini(cards)
    return CompareResponse(papers=cards, synthesis=synthesis, synthesis_model=model_used)


@app.get("/api/papers", response_model=list[PaperSummary])
async def list_papers(request: Request, limit: int = 25) -> list[PaperSummary]:
    """Return recent cached PaperCards for the history sidebar."""
    repo: PaperRepository = request.app.state.repo
    clamped = max(1, min(100, limit))
    return await repo.list_recent(limit=clamped)


@app.get("/api/papers/{paper_id:path}", response_model=PaperCard)
async def get_paper(paper_id: str, request: Request) -> PaperCard:
    """Fetch a cached PaperCard by canonical paper_id (e.g., arxiv:1706.03762)."""
    repo: PaperRepository = request.app.state.repo
    decoded_id = unquote(paper_id)
    card = await repo.get_by_id(decoded_id)
    if not card:
        raise HTTPException(status_code=404, detail=f"Paper not found in cache: {decoded_id}")
    return card
