"""Tests for Citation Lineage & Superseded-By Radar logic."""

import httpx
import pytest
import respx

from app.academic_graph import GroundTruthPaper
from app.lineage import (
    fetch_citation_lineage,
    rank_descendants_and_superseders,
    select_foundational_ancestors,
)
from app.schemas import ImpactMetrics, PaperMetadata


def test_select_foundational_ancestors_filters_reviews() -> None:
    works = [
        {
            "id": "https://openalex.org/W1",
            "title": "A Comprehensive Survey of Neural Networks",
            "type": "review",
            "publication_year": 2022,
            "cited_by_count": 9000,
            "topics": [{"display_name": "Deep Learning"}],
        },
        {
            "id": "https://openalex.org/W2",
            "title": "Sequence to Sequence Learning",
            "type": "article",
            "publication_year": 2014,
            "cited_by_count": 4000,
            "topics": [{"display_name": "Natural Language Processing"}],
        },
        {
            "id": "https://openalex.org/W3",
            "title": "Neural Machine Translation by Jointly Learning to Align",
            "type": "article",
            "publication_year": 2015,
            "cited_by_count": 3500,
            "topics": [{"display_name": "Natural Language Processing"}],
        },
    ]
    ancestors = select_foundational_ancestors(
        works, target_topics=["Natural Language Processing"], limit=4
    )
    titles = [a.title for a in ancestors]
    assert "A Comprehensive Survey of Neural Networks" not in titles
    assert len(ancestors) == 2


def test_rank_descendants_detects_potential_superseder() -> None:
    works = [
        {
            "id": "https://openalex.org/W10",
            "title": "Beyond Standard Attention: Faster Linear Alternatives",
            "type": "article",
            "publication_year": 2025,
            "publication_date": "2025-02-01",
            "cited_by_count": 180,
        },
        {
            "id": "https://openalex.org/W11",
            "title": "Minor Case Study Using Attention",
            "type": "article",
            "publication_year": 2024,
            "publication_date": "2024-06-01",
            "cited_by_count": 4,
        },
    ]
    nodes, signal = rank_descendants_and_superseders(
        works, target_year=2023, target_velocity=20.0, limit=4
    )
    assert signal == "likely_superseded"
    assert nodes[0].signal == "potential_superseder"
    assert nodes[0].openalex_id == "W10"


@pytest.mark.asyncio
async def test_fetch_citation_lineage_cold_start_topic_fallback() -> None:
    paper = GroundTruthPaper(
        paper_id="arxiv:2612.00099",
        canonical_url="https://arxiv.org/abs/2612.00099",
        source_url="https://arxiv.org/abs/2612.00099",
        metadata=PaperMetadata(
            title="Zero Citation Fresh Paper",
            year=2026,
            topics=["Graph Neural Networks"],
        ),
        impact_metrics=ImpactMetrics(citation_count=0, citations_per_year=0.0, impact_tier="Early Preprint"),
        openalex_id="W999",
        referenced_work_ids=["W1"],
        primary_topic_id="T123",
    )

    with respx.mock() as mock:
        mock.get("https://api.openalex.org/works", params__contains={"filter": "ids.openalex:W1"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W1",
                            "title": "Foundational GNN Paper",
                            "type": "article",
                            "publication_year": 2021,
                            "cited_by_count": 500,
                        }
                    ]
                },
            )
        )
        mock.get("https://api.openalex.org/works", params__contains={"sort": "cited_by_count:desc"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W777",
                            "title": "Recent Popular GNN Work",
                            "type": "article",
                            "publication_year": 2026,
                            "cited_by_count": 45,
                        }
                    ]
                },
            )
        )

        async with httpx.AsyncClient() as client:
            lineage = await fetch_citation_lineage(paper, client=client)
            assert lineage.fallback_mode == "same_topic_recent"
            assert lineage.superseded_signal == "none"
            assert len(lineage.ancestors) == 1
            assert len(lineage.descendants) == 1
            assert lineage.descendants[0].signal == "same_topic"
