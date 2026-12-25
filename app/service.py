"""End-to-end orchestration for resolving, enriching, analyzing, and caching PaperCards."""

from datetime import datetime, timedelta, timezone
import httpx

from app.academic_graph import fetch_ground_truth_paper
from app.analyzer import analyze_paper_with_gemini
from app.config import get_settings
from app.db import PaperRepository
from app.lineage import fetch_citation_lineage
from app.resolver import extract_id_from_url, normalize_url_input, resolve_paper_input
from app.schemas import PaperCard


def _is_fresh(card: PaperCard, ttl_hours: int) -> bool:
    updated = card.updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - updated < timedelta(hours=ttl_hours)


async def analyze_paper_url(
    raw_url: str,
    *,
    repo: PaperRepository,
    http_client: httpx.AsyncClient,
    force_refresh: bool = False,
) -> PaperCard:
    """Resolve URL, check cache, fetch graph + lineage + Gemini analysis, and persist."""
    settings = get_settings()
    normalized_input = normalize_url_input(raw_url)

    # Fast cache check via alias or deterministic URL pattern before making external API calls
    if not force_refresh:
        alias_hit = await repo.get_by_alias(normalized_input)
        if alias_hit and _is_fresh(alias_hit, settings.cache_ttl_hours):
            return alias_hit

        direct = extract_id_from_url(normalized_input)
        if direct:
            id_hit = await repo.get_by_id(direct.paper_id)
            if id_hit and _is_fresh(id_hit, settings.cache_ttl_hours):
                return id_hit

    # 1. Resolve canonical ID (or SSRF-safe HTML meta tags)
    target = await resolve_paper_input(
        normalized_input,
        client=http_client,
        user_agent=settings.http_user_agent,
    )

    if not force_refresh:
        id_hit = await repo.get_by_id(target.paper_id)
        if id_hit and _is_fresh(id_hit, settings.cache_ttl_hours):
            return id_hit

    # 2. Ground-truth metadata & deterministic impact metrics
    paper = await fetch_ground_truth_paper(
        target,
        client=http_client,
        user_agent=settings.http_user_agent,
    )

    # 3. Citation Lineage & Superseded-By Radar
    lineage = await fetch_citation_lineage(
        paper,
        client=http_client,
        user_agent=settings.http_user_agent,
    )

    # 4. Grounded Gemini extraction (gracefully degrades to partial_no_llm on missing key/timeout)
    ai_analysis = await analyze_paper_with_gemini(paper, lineage)

    card = PaperCard(
        paper_id=paper.paper_id,
        canonical_url=paper.canonical_url,
        source_url=paper.source_url,
        metadata=paper.metadata,
        impact_metrics=paper.impact_metrics,
        lineage=lineage,
        ai_analysis=ai_analysis,
        analysis_status="complete" if ai_analysis is not None else "partial_no_llm",
        cached=False,
        updated_at=datetime.now(timezone.utc),
    )

    aliases = [normalized_input, target.canonical_url]
    if target.doi:
        aliases.append(f"https://doi.org/{target.doi}")
    if target.arxiv_id:
        aliases.append(f"https://arxiv.org/abs/{target.arxiv_id}")
        aliases.append(f"https://arxiv.org/pdf/{target.arxiv_id}.pdf")

    return await repo.save_card(card, alias_urls=aliases)
