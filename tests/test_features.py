"""Tests for OpenAlex search, PyMuPDF PDF extraction, Deep Analyze, and Compare Matrix."""

import asyncio
import socket
import fitz
import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import get_settings
from app.fulltext import _candidate_pdf_urls, extract_pdf_text
from app.main import app
from app.schemas import CitationLineage, DeepExtraction, GeminiComparison, ImpactMetrics, PaperCard, PaperMetadata
from app.search import search_openalex_papers


def _make_sample_pdf(pages: list[str]) -> bytes:
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(50, 50, 550, 750), text)
    return doc.tobytes()


def test_extract_pdf_text_reads_pages_and_respects_limits() -> None:
    pdf_bytes = _make_sample_pdf(
        [
            "Introduction: We train LoRA on GPT-3 175B with rank r=4.",
            "Experiments: On WikiSQL we achieve 73.4% accuracy with 10000x fewer trainable params.",
            "Limitations: Latency increases slightly if weights are not merged.",
        ]
    )
    text, pages = extract_pdf_text(pdf_bytes, max_pages=2, max_chars=200)
    assert pages == 2
    assert len(text) <= 230  # includes [Page N] prefixes
    assert "LoRA on GPT-3 175B" in text


@pytest.mark.asyncio
async def test_search_openalex_papers() -> None:
    from app.search import _SEARCH_CACHE

    _SEARCH_CACHE.clear()
    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            "https://api.openalex.org/works",
            params__contains={"search": "FlashAttention"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W4281629980",
                            "doi": "https://doi.org/10.48550/arXiv.2205.14135",
                            "ids": {"arxiv": "https://arxiv.org/abs/2205.14135"},
                            "title": "FlashAttention: Fast and Memory-Efficient Exact Attention",
                            "publication_year": 2022,
                            "cited_by_count": 3200,
                            "authorships": [{"author": {"display_name": "Tri Dao"}}],
                            "primary_location": {"source": {"display_name": "NeurIPS"}},
                            "open_access": {"oa_url": "https://arxiv.org/pdf/2205.14135.pdf"},
                        }
                    ]
                },
            )
        )
        async with httpx.AsyncClient() as client:
            items = await search_openalex_papers("FlashAttention", client=client)
            assert len(items) == 1
            assert items[0].paper_id == "arxiv:2205.14135"
            assert items[0].has_oa_pdf is True
            assert items[0].authors == ["Tri Dao"]


@pytest.mark.asyncio
async def test_search_falls_back_to_arxiv_on_rate_limit() -> None:
    from app.search import _SEARCH_CACHE

    _SEARCH_CACHE.clear()
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2205.14135v2</id>
        <title>FlashAttention: Fast and Memory-Efficient Exact Attention</title>
        <published>2022-05-27T00:00:00Z</published>
        <author><name>Tri Dao</name></author>
      </entry>
    </feed>"""
    with respx.mock() as mock:
        mock.get("https://api.openalex.org/works").mock(return_value=httpx.Response(429))
        mock.get("https://api.semanticscholar.org/graph/v1/paper/search").mock(
            return_value=httpx.Response(429)
        )
        mock.get("https://export.arxiv.org/api/query").mock(
            return_value=httpx.Response(200, text=atom_xml)
        )
        mock.get("https://api.crossref.org/works").mock(
            return_value=httpx.Response(200, json={"message": {"items": []}})
        )
        async with httpx.AsyncClient() as client:
            items = await search_openalex_papers("FlashAttention", client=client)
            assert len(items) == 1
            assert items[0].paper_id == "arxiv:2205.14135"
            assert items[0].has_oa_pdf is True


def test_deep_analyze_and_compare_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    get_settings.cache_clear()

    # Patch DNS for safe_fetch_pdf
    loop = asyncio.new_event_loop()

    async def fake_generate(schema_cls, prompt, *, timeout_seconds=12.0):
        if schema_cls is DeepExtraction:
            return (
                DeepExtraction(
                    datasets_and_benchmarks=["WMT14 EN-DE", "WMT14 EN-FR"],
                    hyperparameters_and_setup=["8 layers, d_model=512, 8 heads"],
                    quantitative_results=["28.4 BLEU on WMT14 EN-DE"],
                    limitations_and_caveats=["Quadratic attention complexity O(N^2)"],
                    reproducibility_notes="Trained on 8 P100 GPUs for 3.5 days.",
                ),
                "gemini-3.5-flash-lite",
            )
        if schema_cls is GeminiComparison:
            return (
                GeminiComparison(
                    executive_verdict="Paper 1 introduces Transformers; Paper 2 adapts them efficiently.",
                    shared_ground=["Both target sequence/language modeling architectures"],
                    key_tradeoffs=["Full pretraining vs low-rank adaptation"],
                    contradictions_or_gaps=["Evaluated on different benchmarks"],
                    when_to_choose_each=["Choose Paper 1 for base architecture", "Choose Paper 2 for fine-tuning"],
                ),
                "gemini-3.5-flash-lite",
            )
        return None, None

    monkeypatch.setattr("app.fulltext.generate_structured_json", fake_generate)
    monkeypatch.setattr("app.main.compare_papers_with_gemini", lambda cards: fake_generate(GeminiComparison, ""))

    sample_pdf = _make_sample_pdf(
        [
            "Abstract and Introduction: Transformer achieves 28.4 BLEU on WMT14 EN-DE with d_model=512. " * 6
        ]
    )

    with respx.mock() as mock:
        mock.get("https://api.openalex.org/works/https://doi.org/10.48550/arXiv.1706.03762").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "https://openalex.org/W1",
                    "doi": "https://doi.org/10.48550/arXiv.1706.03762",
                    "title": "Attention Is All You Need",
                    "publication_year": 2017,
                    "publication_date": "2017-06-12",
                    "cited_by_count": 100000,
                    "open_access": {"oa_url": "https://arxiv.org/pdf/1706.03762.pdf"},
                    "abstract_inverted_index": {"Transformer": [0], "model.": [1]},
                    "referenced_works": [],
                },
            )
        )
        mock.get("https://api.openalex.org/works/https://doi.org/10.48550/arXiv.2106.09685").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "https://openalex.org/W2",
                    "doi": "https://doi.org/10.48550/arXiv.2106.09685",
                    "title": "LoRA: Low-Rank Adaptation",
                    "publication_year": 2021,
                    "publication_date": "2021-06-17",
                    "cited_by_count": 40000,
                    "open_access": {"oa_url": "https://arxiv.org/pdf/2106.09685.pdf"},
                    "abstract_inverted_index": {"Low-rank": [0], "adaptation.": [1]},
                    "referenced_works": [],
                },
            )
        )
        mock.get("https://api.openalex.org/works", params__contains={"sort": "cited_by_count:desc"}).mock(
            return_value=httpx.Response(200, json={"results": []})
        )
        mock.get("https://arxiv.org/pdf/1706.03762.pdf").mock(
            return_value=httpx.Response(
                200,
                content=sample_pdf,
                headers={"content-type": "application/pdf"},
            )
        )

        # Mock DNS lookup inside active TestClient loop via validate_url_target
        async def allow_url(url: str) -> str:
            return url

        monkeypatch.setattr("app.ssrf.validate_url_target", allow_url)

        with TestClient(app) as client:
            r1 = client.post("/api/analyze", json={"url": "https://arxiv.org/abs/1706.03762"})
            r2 = client.post("/api/analyze", json={"url": "https://arxiv.org/abs/2106.09685"})
            assert r1.status_code == 200
            assert r2.status_code == 200

            # Deep analyze PDF
            deep = client.post("/api/papers/arxiv:1706.03762/deep-analyze")
            assert deep.status_code == 200
            djson = deep.json()
            assert djson["deep_analysis"]["extracted_pages"] == 1
            assert "WMT14 EN-DE" in djson["deep_analysis"]["datasets_and_benchmarks"]

            # Compare Matrix
            cmp_resp = client.post(
                "/api/compare",
                json={"paper_ids": ["arxiv:1706.03762", "arxiv:2106.09685"]},
            )
            assert cmp_resp.status_code == 200
            cjson = cmp_resp.json()
            assert len(cjson["papers"]) == 2
            assert cjson["synthesis"]["executive_verdict"].startswith("Paper 1")

            # Validation: <2 distinct IDs rejected
            bad_cmp = client.post(
                "/api/compare",
                json={"paper_ids": ["arxiv:1706.03762", "arxiv:1706.03762"]},
            )
            assert bad_cmp.status_code == 400
    loop.close()


def test_candidate_pdf_urls_prefers_arxiv_over_html_landing_page() -> None:
    from datetime import datetime, timezone

    card = PaperCard(
        paper_id="arxiv:2106.09685",
        canonical_url="https://arxiv.org/abs/2106.09685",
        source_url="https://arxiv.org/abs/2106.09685",
        metadata=PaperMetadata(
            title="LoRA",
            arxiv_id="2106.09685",
            open_access_pdf="https://openreview.net/forum?id=nZeVKeeFYf9",
        ),
        impact_metrics=ImpactMetrics(),
        lineage=CitationLineage(),
        updated_at=datetime.now(timezone.utc),
    )
    urls = _candidate_pdf_urls(card)
    assert urls[0] == "https://arxiv.org/pdf/2106.09685.pdf"
    assert "https://openreview.net/pdf?id=nZeVKeeFYf9" in urls
