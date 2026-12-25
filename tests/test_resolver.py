"""Tests for URL normalization, canonical ID extraction, and HTML meta fallback."""

import asyncio
import socket
import httpx
import pytest
import respx

from app.resolver import (
    extract_id_from_url,
    normalize_url_input,
    parse_citation_meta_tags,
    resolve_paper_input,
)


def test_normalize_url_input() -> None:
    assert normalize_url_input("arXiv:1706.03762v5") == "https://arxiv.org/abs/1706.03762"
    assert normalize_url_input("doi:10.1038/nature14539") == "https://doi.org/10.1038/nature14539"
    assert normalize_url_input("10.1145/12345.67890") == "https://doi.org/10.1145/12345.67890"


@pytest.mark.parametrize(
    "url,expected_id",
    [
        ("https://arxiv.org/abs/1706.03762", "arxiv:1706.03762"),
        ("https://arxiv.org/pdf/1706.03762v7.pdf", "arxiv:1706.03762"),
        ("https://arxiv.org/html/2401.00001v1", "arxiv:2401.00001"),
        ("https://doi.org/10.48550/arXiv.2106.09685", "arxiv:2106.09685"),
        ("https://openreview.net/forum?id=rJgMlhRctm", "openreview:rJgMlhRctm"),
        ("https://pubmed.ncbi.nlm.nih.gov/34265844/", "pmid:34265844"),
        ("https://aclanthology.org/2020.acl-main.463/", "doi:10.18653/v1/2020.acl-main.463"),
        ("https://dl.acm.org/doi/10.1145/3292500.3330919", "doi:10.1145/3292500.3330919"),
    ],
)
def test_extract_id_from_url(url: str, expected_id: str) -> None:
    target = extract_id_from_url(url)
    assert target is not None
    assert target.paper_id == expected_id


def test_parse_citation_meta_tags() -> None:
    html = """
    <html><head>
      <meta name="citation_title" content="Deep Graph Diffusion" />
      <meta name="citation_author" content="Alice Smith" />
      <meta name="citation_author" content="Bob Jones" />
      <meta name="citation_doi" content="10.1016/j.eswa.2026.133046" />
      <meta name="citation_journal_title" content="Expert Systems with Applications" />
      <meta name="citation_publication_date" content="2026/02/15" />
      <meta name="citation_pdf_url" content="https://publisher.example/paper.pdf" />
    </head></html>
    """
    doi, arxiv_id, pmid, fb = parse_citation_meta_tags(html, "https://publisher.example/article/1")
    assert doi == "10.1016/j.eswa.2026.133046"
    assert arxiv_id is None
    assert pmid is None
    assert fb.title == "Deep Graph Diffusion"
    assert fb.authors == ["Alice Smith", "Bob Jones"]
    assert fb.venue == "Expert Systems with Applications"
    assert fb.year == 2026


@pytest.mark.asyncio
async def test_resolve_unknown_url_upgrades_via_html_meta(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo.__get__(loop, type(loop)))

    html = '<html><head><meta name="citation_doi" content="10.1038/s41586-021-03819-2" /></head></html>'
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://journal.example.org/paper/42").mock(
            return_value=httpx.Response(200, text=html, headers={"content-type": "text/html"})
        )
        async with httpx.AsyncClient() as client:
            resolved = await resolve_paper_input(
                "https://journal.example.org/paper/42", client=client
            )
            assert resolved.paper_id == "doi:10.1038/s41586-021-03819-2"
            assert resolved.doi == "10.1038/s41586-021-03819-2"


@pytest.mark.asyncio
async def test_resolve_sciencedirect_pii_via_crossref(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo.__get__(loop, type(loop)))

    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            "https://api.crossref.org/works",
            params__contains={"filter": "alternative-id:S0957417421010095"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1016/j.eswa.2021.115613",
                                "title": ["Ordering of interval-valued Fermatean fuzzy sets"],
                                "container-title": ["Expert Systems with Applications"],
                                "issued": {"date-parts": [[2021]]},
                            }
                        ]
                    }
                },
            )
        )
        async with httpx.AsyncClient() as client:
            resolved = await resolve_paper_input(
                "https://www.sciencedirect.com/science/article/abs/pii/S0957417421010095",
                client=client,
            )
            assert resolved.paper_id == "doi:10.1016/j.eswa.2021.115613"
            assert resolved.doi == "10.1016/j.eswa.2021.115613"
            assert resolved.html_fallback is not None
            assert resolved.html_fallback.title == "Ordering of interval-valued Fermatean fuzzy sets"


@pytest.mark.asyncio
async def test_resolve_403_publisher_falls_back_to_openalex_landing_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo.__get__(loop, type(loop)))

    url = "https://ieeexplore.ieee.org/document/7780459"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(url).mock(return_value=httpx.Response(403))
        mock.get(
            "https://api.openalex.org/works",
            params__contains={"filter": f"locations.landing_page_url:{url}"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W2194775991",
                            "doi": "https://doi.org/10.1109/CVPR.2016.90",
                        }
                    ]
                },
            )
        )
        async with httpx.AsyncClient() as client:
            resolved = await resolve_paper_input(url, client=client)
            assert resolved.paper_id == "doi:10.1109/cvpr.2016.90"
            assert resolved.doi == "10.1109/CVPR.2016.90"


@pytest.mark.asyncio
async def test_resolve_403_publisher_unmatched_raises_helpful_lookup_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(self, host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo.__get__(loop, type(loop)))

    url = "https://blocked.example.org/paper/999"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(url).mock(return_value=httpx.Response(403))
        mock.get(
            "https://api.openalex.org/works",
            params__contains={"filter": f"locations.landing_page_url:{url}"},
        ).mock(return_value=httpx.Response(200, json={"results": []}))
        mock.get(
            f"https://api.semanticscholar.org/graph/v1/paper/URL:{url}",
        ).mock(return_value=httpx.Response(404))

        async with httpx.AsyncClient() as client:
            with pytest.raises(LookupError, match="Publisher blocked automated HTML access"):
                await resolve_paper_input(url, client=client)
