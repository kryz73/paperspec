"""Citation Lineage & 'Superseded By' Radar built on OpenAlex citation graphs."""

import asyncio
import math
import re
import httpx

from app.academic_graph import (
    OPENALEX_BASE,
    GroundTruthPaper,
    compute_age_years,
    short_openalex_id,
    work_canonical_id_and_url,
)
from app.schemas import CitationLineage, LineageNode

LINEAGE_SELECT = (
    "id,doi,ids,title,publication_year,publication_date,type,"
    "authorships,primary_location,cited_by_count,topics"
)

_SURVEY_TITLE_RE = re.compile(r"\b(survey|review|overview|tutorial|meta-analysis)\b", re.IGNORECASE)
_SUPERSEDER_CUE_RE = re.compile(
    r"\b(beyond|revisiting|rethinking|faster|efficient|improved|improving|"
    r"limitations of|unified|scalable|flash|revisited|replaces|outperforming)\b",
    re.IGNORECASE,
)


def _is_review_work(work: dict) -> bool:
    if work.get("type") == "review":
        return True
    title = work.get("title") or ""
    return bool(_SURVEY_TITLE_RE.search(title))


def _work_to_node(
    work: dict,
    *,
    relation: str,
    signal: str,
    reason: str,
) -> LineageNode:
    paper_id, url = work_canonical_id_and_url(work)
    authors = [
        a["author"]["display_name"]
        for a in (work.get("authorships") or [])[:5]
        if isinstance(a, dict) and isinstance(a.get("author"), dict) and a["author"].get("display_name")
    ]
    loc = work.get("primary_location") or {}
    source = loc.get("source") or {}
    venue = source.get("display_name") or work.get("type")
    year = work.get("publication_year")
    pub_date = work.get("publication_date")
    citations = int(work.get("cited_by_count") or 0)
    _, floored_age = compute_age_years(pub_date, year)
    velocity = round(citations / floored_age, 2)

    return LineageNode(
        paper_id=paper_id,
        openalex_id=short_openalex_id(work.get("id")),
        title=work.get("title") or "Untitled Work",
        authors=authors,
        venue=venue,
        year=year,
        citation_count=citations,
        citations_per_year=velocity,
        url=url,
        relation=relation,  # type: ignore[arg-type]
        signal=signal,      # type: ignore[arg-type]
        reason=reason,
    )


def select_foundational_ancestors(
    works: list[dict],
    *,
    target_topics: list[str],
    limit: int = 4,
) -> list[LineageNode]:
    """Filter survey noise and select the top foundational ancestor works."""
    if not works:
        return []

    target_topic_set = {t.lower() for t in target_topics}
    primary_works = [w for w in works if not _is_review_work(w)]
    pool = primary_works if len(primary_works) >= 2 else works

    def score_ancestor(w: dict) -> float:
        citations = int(w.get("cited_by_count") or 0)
        work_topics = {
            t["display_name"].lower()
            for t in (w.get("topics") or [])[:4]
            if isinstance(t, dict) and t.get("display_name")
        }
        overlap = len(target_topic_set & work_topics)
        return math.log1p(citations) + (overlap * 2.5)

    ranked = sorted(pool, key=score_ancestor, reverse=True)[:limit]
    nodes: list[LineageNode] = []
    for w in ranked:
        citations = int(w.get("cited_by_count") or 0)
        nodes.append(
            _work_to_node(
                w,
                relation="ancestor",
                signal="foundational",
                reason=f"Referenced prior work ({citations:,} citations)",
            )
        )
    return nodes


def rank_descendants_and_superseders(
    works: list[dict],
    *,
    target_year: int | None,
    target_velocity: float,
    limit: int = 4,
) -> tuple[list[LineageNode], str]:
    """Identify high-momentum extensions and potential superseders among citing works."""
    if not works:
        return [], "none"

    scored: list[tuple[float, str, str, dict]] = []
    min_year = target_year or 0

    for w in works:
        pub_year = w.get("publication_year") or 0
        if pub_year and min_year and pub_year < min_year:
            continue

        title = w.get("title") or ""
        citations = int(w.get("cited_by_count") or 0)
        _, floored_age = compute_age_years(w.get("publication_date"), pub_year or None)
        velocity = citations / floored_age
        is_review = _is_review_work(w)
        has_cue = bool(_SUPERSEDER_CUE_RE.search(title))

        # Potential superseder: non-review newer work with strong relative velocity or explicit improvement cue
        velocity_threshold = max(6.0, target_velocity * 0.75)
        is_potential_superseder = (
            not is_review
            and (
                (velocity >= velocity_threshold and citations >= 5)
                or (has_cue and (velocity >= 3.0 or citations >= 10))
            )
        )

        if is_potential_superseder:
            signal = "potential_superseder"
            reason = (
                f"High-velocity follow-up ({velocity:.1f} cit/yr)"
                if velocity >= velocity_threshold
                else "Direct follow-up / improvement title signal"
            )
        else:
            signal = "extension"
            reason = (
                f"Recent citing survey ({citations:,} cit)"
                if is_review
                else f"Citing follow-up ({citations:,} cit)"
            )

        rank_score = (
            (15.0 if is_potential_superseder else 0.0)
            + math.log1p(velocity) * 3.0
            + math.log1p(citations)
            + (pub_year - min_year) * 0.5
        )
        scored.append((rank_score, signal, reason, w))

    scored.sort(key=lambda item: item[0], reverse=True)
    top = scored[:limit]
    nodes = [
        _work_to_node(w, relation="descendant", signal=signal, reason=reason)
        for _, signal, reason, w in top
    ]

    if any(n.signal == "potential_superseder" for n in nodes):
        superseded_signal = "likely_superseded"
    elif nodes:
        superseded_signal = "active_followups"
    else:
        superseded_signal = "none"

    return nodes, superseded_signal


async def _fetch_ancestors(
    ref_ids: list[str],
    *,
    client: httpx.AsyncClient,
    user_agent: str,
) -> list[dict]:
    if not ref_ids:
        return []
    batch = ref_ids[:40]
    try:
        resp = await client.get(
            f"{OPENALEX_BASE}/works",
            params={
                "filter": f"ids.openalex:{'|'.join(batch)}",
                "per-page": len(batch),
                "select": LINEAGE_SELECT,
            },
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=6.0,
        )
        resp.raise_for_status()
        return resp.json().get("results") or []
    except (httpx.HTTPError, ValueError):
        return []


async def _fetch_citing_works(
    openalex_id: str,
    *,
    client: httpx.AsyncClient,
    user_agent: str,
) -> list[dict]:
    """Fetch top-cited and recent high-momentum citing works, deduplicated by ID."""
    from datetime import datetime, timezone

    recent_year = datetime.now(timezone.utc).year - 2
    headers = {"User-Agent": user_agent, "Accept": "application/json"}

    async def query(filter_expr: str) -> list[dict]:
        try:
            resp = await client.get(
                f"{OPENALEX_BASE}/works",
                params={
                    "filter": filter_expr,
                    "sort": "cited_by_count:desc",
                    "per-page": 15,
                    "select": LINEAGE_SELECT,
                },
                headers=headers,
                timeout=6.0,
            )
            resp.raise_for_status()
            return resp.json().get("results") or []
        except (httpx.HTTPError, ValueError):
            return []

    top_all, top_recent = await asyncio.gather(
        query(f"cites:{openalex_id}"),
        query(f"cites:{openalex_id},publication_year:>{recent_year}"),
    )

    seen: set[str] = set()
    merged: list[dict] = []
    for work in [*top_all, *top_recent]:
        wid = work.get("id")
        if wid and wid not in seen:
            seen.add(wid)
            merged.append(work)
    return merged


async def _fetch_same_topic_recent(
    topic_id: str,
    *,
    exclude_oa_id: str | None,
    min_year: int,
    client: httpx.AsyncClient,
    user_agent: str,
) -> list[dict]:
    try:
        resp = await client.get(
            f"{OPENALEX_BASE}/works",
            params={
                "filter": f"topics.id:{topic_id},publication_year:>{min_year - 1}",
                "sort": "cited_by_count:desc",
                "per-page": 6,
                "select": LINEAGE_SELECT,
            },
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=6.0,
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        return [
            w for w in results if short_openalex_id(w.get("id")) != exclude_oa_id
        ][:4]
    except (httpx.HTTPError, ValueError):
        return []


async def fetch_citation_lineage(
    paper: GroundTruthPaper,
    *,
    client: httpx.AsyncClient,
    user_agent: str = "PaperSpec/0.1",
) -> CitationLineage:
    """Build Citation Lineage & Superseded-By Radar for a resolved paper."""
    if not paper.openalex_id:
        return CitationLineage(
            superseded_signal="none",
            fallback_mode="unavailable",
            ancestors=[],
            descendants=[],
            total_referenced_works=0,
            total_citing_works=0,
        )

    ancestors_task = _fetch_ancestors(
        paper.referenced_work_ids, client=client, user_agent=user_agent
    )
    if paper.impact_metrics.citation_count > 0:
        citing_task = _fetch_citing_works(
            paper.openalex_id, client=client, user_agent=user_agent
        )
        raw_ancestors, raw_citing = await asyncio.gather(ancestors_task, citing_task)
    else:
        raw_ancestors = await ancestors_task
        raw_citing = []

    ancestors = select_foundational_ancestors(
        raw_ancestors, target_topics=paper.metadata.topics, limit=4
    )

    if raw_citing:
        descendants, superseded_signal = rank_descendants_and_superseders(
            raw_citing,
            target_year=paper.metadata.year,
            target_velocity=paper.impact_metrics.citations_per_year,
            limit=4,
        )
        fallback_mode = "citation_graph"
    elif paper.primary_topic_id:
        min_year = max(2020, (paper.metadata.year or 2025) - 1)
        topic_works = await _fetch_same_topic_recent(
            paper.primary_topic_id,
            exclude_oa_id=paper.openalex_id,
            min_year=min_year,
            client=client,
            user_agent=user_agent,
        )
        descendants = [
            _work_to_node(
                w,
                relation="related_topic",
                signal="same_topic",
                reason=f"Recent momentum in same topic ({int(w.get('cited_by_count') or 0):,} cit)",
            )
            for w in topic_works
        ]
        superseded_signal = "none"
        fallback_mode = "same_topic_recent" if descendants else "citation_graph"
    else:
        descendants = []
        superseded_signal = "none"
        fallback_mode = "citation_graph"

    return CitationLineage(
        superseded_signal=superseded_signal,  # type: ignore[arg-type]
        fallback_mode=fallback_mode,          # type: ignore[arg-type]
        ancestors=ancestors,
        descendants=descendants,
        total_referenced_works=len(paper.referenced_work_ids),
        total_citing_works=paper.impact_metrics.citation_count,
    )
