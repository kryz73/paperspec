"""Tests for OpenAlex abstract reconstruction, deterministic impact tiers, and ArXiv fallback."""

from datetime import datetime, timezone
import httpx
import pytest
import respx

from app.academic_graph import (
    compute_impact_metrics,
    fetch_ground_truth_paper,
    reconstruct_abstract,
)
from app.resolver import ResolvedTarget


def test_reconstruct_abstract() -> None:
    inv = {"Attention": [0], "is": [1], "all": [2], "you": [3], "need.": [4]}
    assert reconstruct_abstract(inv) == "Attention is all you need."
    assert reconstruct_abstract(None) is None
    assert reconstruct_abstract({}) is None


def test_compute_impact_metrics_early_preprint_and_seminal() -> None:
    now = datetime(2026, 12, 14, tzinfo=timezone.utc)

    fresh = compute_impact_metrics(
        citation_count=2,
        publication_date="2026-11-01",
        year=2026,
        now=now,
    )
    assert fresh.impact_tier == "Early Preprint"
    assert fresh.age_years == 0.5  # floored to prevent velocity spike
    assert fresh.citations_per_year == 4.0

    seminal = compute_impact_metrics(
        citation_count=50000,
        publication_date="2017-06-12",
        year=2017,
        fwci=42.5,
        now=now,
    )
    assert seminal.impact_tier == "Seminal"
    assert seminal.computed_impact_score >= 90


@pytest.mark.asyncio
async def test_fetch_ground_truth_falls_back_to_arxiv_atom() -> None:
    target = ResolvedTarget(
        paper_id="arxiv:2612.00001",
        canonical_url="https://arxiv.org/abs/2612.00001",
        source_url="https://arxiv.org/abs/2612.00001",
        arxiv_id="2612.00001",
        doi="10.48550/arXiv.2612.00001",
    )
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Brand New 2026 Preprint</title>
        <summary>We propose a novel verified architecture.</summary>
        <published>2026-12-01T00:00:00Z</published>
        <author><name>Jane Doe</name></author>
        <category term="cs.LG" />
      </entry>
    </feed>
    """
    with respx.mock() as mock:
        mock.get("https://api.openalex.org/works/https://doi.org/10.48550/arXiv.2612.00001").mock(
            return_value=httpx.Response(404)
        )
        mock.get("https://api.openalex.org/works/https://arxiv.org/abs/2612.00001").mock(
            return_value=httpx.Response(404)
        )
        mock.get("https://export.arxiv.org/api/query").mock(
            return_value=httpx.Response(200, text=atom_xml)
        )

        async with httpx.AsyncClient() as client:
            paper = await fetch_ground_truth_paper(target, client=client)
            assert paper.metadata.source_provider == "arxiv"
            assert paper.metadata.title == "Brand New 2026 Preprint"
            assert paper.metadata.authors == ["Jane Doe"]
            assert paper.metadata.abstract == "We propose a novel verified architecture."
            assert paper.impact_metrics.impact_tier == "Early Preprint"
