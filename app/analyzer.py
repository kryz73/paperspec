"""Grounded Gemini structured JSON extraction using google-genai SDK."""

import asyncio
from typing import TypeVar
from google import genai
from google.genai import types
from pydantic import BaseModel

from app.academic_graph import GroundTruthPaper
from app.config import get_settings
from app.schemas import (
    AIAnalysis,
    CitationLineage,
    GeminiComparison,
    GeminiExtraction,
    PaperCard,
)

SchemaT = TypeVar("SchemaT", bound=BaseModel)


async def generate_structured_json(
    schema_cls: type[SchemaT],
    prompt: str,
    *,
    timeout_seconds: float = 12.0,
) -> tuple[SchemaT | None, str | None]:
    """Call Gemini with Pydantic JSON schema enforcement and strict timeout."""
    settings = get_settings()
    api_key = settings.effective_gemini_key
    if not api_key:
        return None, None

    client = genai.Client(api_key=api_key)
    try:
        response = await asyncio.wait_for(
            client.aio.models.generate_content(
                model=settings.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_json_schema=schema_cls.model_json_schema(),
                ),
            ),
            timeout=timeout_seconds,
        )
    except (asyncio.TimeoutError, Exception):
        return None, None

    if not response.text:
        return None, None

    try:
        parsed = schema_cls.model_validate_json(response.text)
    except Exception:
        return None, None

    return parsed, settings.gemini_model


def _build_grounded_prompt(paper: GroundTruthPaper, lineage: CitationLineage) -> str:
    meta = paper.metadata
    metrics = paper.impact_metrics
    abstract_text = meta.abstract.strip() if meta.abstract and len(meta.abstract.strip()) > 20 else None

    ancestors_block = "\n".join(
        f"- [{n.year or '?'}] {n.title} ({n.citation_count:,} citations, venue: {n.venue or 'Unknown'})"
        for n in lineage.ancestors
    ) or "- None retrieved"

    descendants_block = "\n".join(
        f"- [{n.year or '?'}] {n.title} ({n.citations_per_year:.1f} cit/yr, signal: {n.signal})"
        for n in lineage.descendants
    ) or "- None retrieved"

    return f"""Analyze the following verified academic paper record and produce a strict, grounded technical summary.

CRITICAL GROUNDING RULES:
1. Rely ONLY on the provided title, venue, topics, abstract, impact metrics, and citation lineage below.
2. Do NOT invent experimental numbers, datasets, architectures, or author claims that are not present in the abstract.
3. If Abstract is marked UNAVAILABLE, state explicitly in methodology and key_findings that only title/venue/lineage metadata was available.
4. For delta_vs_prior_art, explain how this work builds on or differs from the retrieved Ancestor Works and note any Follow-up/Superseder signals strictly from the provided lineage.
5. For impact_rationale, cite the exact venue, publication age, citation count ({metrics.citation_count}), and velocity ({metrics.citations_per_year}/yr) matching the deterministic tier '{metrics.impact_tier}'.

VERIFIED PAPER METADATA:
- Title: {meta.title}
- Venue: {meta.venue or 'Unknown'}
- Year: {meta.year or 'Unknown'} (Age used: {metrics.age_years} yrs)
- Topics: {', '.join(meta.topics) if meta.topics else 'None provided'}
- Citation Count: {metrics.citation_count}
- Citations/Year: {metrics.citations_per_year}
- FWCI (Field-Weighted Citation Impact): {metrics.fwci if metrics.fwci is not None else 'N/A'}
- Deterministic Impact Tier: {metrics.impact_tier}
- Superseded-By Radar Signal: {lineage.superseded_signal} (mode: {lineage.fallback_mode})

ABSTRACT:
{abstract_text if abstract_text else 'UNAVAILABLE (title-only metadata)'}

RETRIEVED ANCESTOR WORKS (Builds On):
{ancestors_block}

RETRIEVED FOLLOW-UP / RELATED WORKS:
{descendants_block}
"""


async def analyze_paper_with_gemini(
    paper: GroundTruthPaper,
    lineage: CitationLineage,
    *,
    timeout_seconds: float = 12.0,
) -> AIAnalysis | None:
    """Synthesize grounded PaperCard intelligence from verified metadata & lineage."""
    prompt = _build_grounded_prompt(paper, lineage)
    abstract_available = bool(
        paper.metadata.abstract and len(paper.metadata.abstract.strip()) > 20
    )

    extracted, model_used = await generate_structured_json(
        GeminiExtraction, prompt, timeout_seconds=timeout_seconds
    )
    if not extracted or not model_used:
        return None

    return AIAnalysis(
        **extracted.model_dump(),
        impact_tier=paper.impact_metrics.impact_tier,
        abstract_available=abstract_available,
        model_used=model_used,
    )


async def compare_papers_with_gemini(
    cards: list[PaperCard],
    *,
    timeout_seconds: float = 14.0,
) -> tuple[GeminiComparison | None, str | None]:
    """Compare 2-4 verified PaperCards strictly from their retrieved metadata/analyses."""
    blocks: list[str] = []
    for idx, c in enumerate(cards, start=1):
        ai = c.ai_analysis
        deep = c.deep_analysis
        blocks.append(
            f"""PAPER {idx}: {c.metadata.title}
- ID: {c.paper_id} | Venue: {c.metadata.venue or 'Unknown'} ({c.metadata.year or '?'})
- Citations: {c.impact_metrics.citation_count} ({c.impact_metrics.citations_per_year}/yr) | Score: {c.impact_metrics.computed_impact_score}/100 | Tier: {c.impact_metrics.impact_tier}
- Superseded Radar: {c.lineage.superseded_signal}
- Field: {ai.primary_field if ai else 'Unknown'}
- Summary: {ai.one_line_summary if ai else (c.metadata.abstract or 'N/A')[:350]}
- Methodology: {'; '.join(ai.methodology) if ai else 'N/A'}
- Findings: {'; '.join(ai.key_findings) if ai else 'N/A'}
- Deep PDF Datasets: {'; '.join(deep.datasets_and_benchmarks) if deep else 'Not extracted'}
- Deep PDF Limitations: {'; '.join(deep.limitations_and_caveats) if deep else 'Not extracted'}"""
        )

    prompt = f"""Compare these {len(cards)} verified academic papers strictly using the provided fields.
Do NOT invent benchmark scores, datasets, or claims not present below. If papers evaluate on different tasks or metrics, explicitly flag them as incomparable in contradictions_or_gaps. Provide exactly {len(cards)} entries in when_to_choose_each (one per paper in order).

{chr(10).join(blocks)}
"""
    return await generate_structured_json(
        GeminiComparison, prompt, timeout_seconds=timeout_seconds
    )
