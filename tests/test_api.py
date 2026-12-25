"""End-to-end FastAPI endpoint tests with mocked upstream academic APIs."""

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import get_settings
from app.db import PaperRepository, _normalize_pg_conninfo
from app.main import app


def test_normalize_pg_conninfo() -> None:
    assert (
        _normalize_pg_conninfo("postgres://user:pw@ep-cool.neon.tech/paperspec")
        == "postgresql://user:pw@ep-cool.neon.tech/paperspec?sslmode=require"
    )
    assert (
        _normalize_pg_conninfo("postgresql://postgres:postgres@localhost:5432/paperspec")
        == "postgresql://postgres:postgres@localhost:5432/paperspec"
    )
    assert _normalize_pg_conninfo("postgresql:///paperspec") == "postgresql:///paperspec"
    assert (
        _normalize_pg_conninfo("postgresql:///paperspec?host=/var/run/postgresql")
        == "postgresql:///paperspec?host=/var/run/postgresql"
    )
    assert (
        _normalize_pg_conninfo("postgresql:///paperspec")
        == "postgresql:///paperspec"
    )


@pytest.mark.asyncio
async def test_repository_falls_back_on_bad_postgres_url() -> None:
    repo = PaperRepository("postgresql://postgres:wrong@127.0.0.1:1/nonexistent")
    await repo.init()
    assert repo.using_postgres is False
    assert repo.db_error is not None
    await repo.close()


def test_api_analyze_cache_and_ssrf_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    get_settings.cache_clear()

    with respx.mock() as mock:
        mock.get("https://api.openalex.org/works/https://doi.org/10.48550/arXiv.1706.03762").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "https://openalex.org/W2626778328",
                    "doi": "https://doi.org/10.48550/arXiv.1706.03762",
                    "title": "Attention Is All You Need",
                    "publication_year": 2017,
                    "publication_date": "2017-06-12",
                    "type": "article",
                    "authorships": [
                        {"author": {"display_name": "Ashish Vaswani"}, "institutions": [{"display_name": "Google"}]}
                    ],
                    "primary_location": {"source": {"display_name": "NeurIPS"}},
                    "cited_by_count": 120000,
                    "counts_by_year": [{"year": 2025, "cited_by_count": 20000}],
                    "fwci": 55.2,
                    "topics": [{"display_name": "Natural Language Processing"}],
                    "primary_topic": {"id": "https://openalex.org/T100"},
                    "open_access": {"oa_url": "https://arxiv.org/pdf/1706.03762.pdf"},
                    "abstract_inverted_index": {"The": [0], "dominant": [1], "sequence": [2], "model.": [3]},
                    "referenced_works": [],
                },
            )
        )
        mock.get("https://api.openalex.org/works", params__contains={"filter": "cites:W2626778328"}).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W555",
                            "title": "FlashAttention: Fast and Memory-Efficient Exact Attention",
                            "type": "article",
                            "publication_year": 2022,
                            "publication_date": "2022-05-27",
                            "cited_by_count": 3200,
                        }
                    ]
                },
            )
        )
        mock.get(
            url__regex=r"https://api\.openalex\.org/works\?filter=cites%3AW2626778328%2Cpublication_year.*",
        ).mock(return_value=httpx.Response(200, json={"results": []}))

        with TestClient(app) as client:
            index_resp = client.get("/")
            assert index_resp.status_code == 200
            assert "PaperSpec" in index_resp.text

            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            # 1. SSRF attempt blocked with 400
            bad = client.post("/api/analyze", json={"url": "http://169.254.169.254/latest/meta-data/"})
            assert bad.status_code == 400

            # 2. First call resolves live (degraded partial_no_llm because GEMINI_API_KEY is empty)
            r1 = client.post("/api/analyze", json={"url": "https://arxiv.org/abs/1706.03762"})
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["paper_id"] == "arxiv:1706.03762"
            assert d1["cached"] is False
            assert d1["analysis_status"] == "partial_no_llm"
            assert d1["impact_metrics"]["impact_tier"] == "Seminal"
            assert d1["lineage"]["superseded_signal"] == "likely_superseded"

            # 3. PDF variant hits cache via alias/canonical ID without re-fetching OpenAlex
            r2 = client.post("/api/analyze", json={"url": "https://arxiv.org/pdf/1706.03762.pdf"})
            assert r2.status_code == 200
            assert r2.json()["cached"] is True

            # 4. History & Get by ID
            hist = client.get("/api/papers")
            assert hist.status_code == 200
            assert len(hist.json()) == 1

            by_id = client.get("/api/papers/arxiv:1706.03762")
            assert by_id.status_code == 200
            assert by_id.json()["metadata"]["title"] == "Attention Is All You Need"
