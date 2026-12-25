"""Resilient title & keyword paper search (OpenAlex -> Semantic Scholar -> ArXiv/Crossref) with short TTL cache."""

import re
import time
import xml.etree.ElementTree as ET
import httpx

from app.academic_graph import ARXIV_API_URL, OPENALEX_BASE, work_canonical_id_and_url
from app.schemas import SearchResultItem

_SEARCH_CACHE: dict[tuple[str, int], tuple[float, list[SearchResultItem]]] = {}
_CACHE_TTL_SECONDS = 300.0


def _work_to_search_item(work: dict) -> SearchResultItem | None:
    title = (work.get("title") or "").strip()
    if not title:
        return None

    paper_id, url = work_canonical_id_and_url(work)
    ids = work.get("ids") or {}
    authors = [
        a["author"]["display_name"]
        for a in (work.get("authorships") or [])[:4]
        if isinstance(a, dict) and isinstance(a.get("author"), dict) and a["author"].get("display_name")
    ]
    loc = work.get("primary_location") or {}
    source = loc.get("source") or {}
    venue = source.get("display_name") or work.get("type")
    oa = work.get("open_access") or {}
    has_oa_pdf = bool(oa.get("oa_url") or loc.get("pdf_url") or isinstance(ids.get("arxiv"), str))

    return SearchResultItem(
        paper_id=paper_id,
        url=url,
        title=title,
        authors=authors,
        venue=venue,
        year=work.get("publication_year"),
        citation_count=int(work.get("cited_by_count") or 0),
        has_oa_pdf=has_oa_pdf,
    )


async def _search_semantic_scholar(
    query: str, *, client: httpx.AsyncClient, user_agent: str, limit: int
) -> list[SearchResultItem]:
    resp = await client.get(
        "https://api.semanticscholar.org/graph/v1/paper/search",
        params={
            "query": query,
            "limit": limit,
            "fields": "title,authors,venue,year,citationCount,externalIds,openAccessPdf",
        },
        headers={"User-Agent": user_agent, "Accept": "application/json"},
        timeout=5.0,
    )
    resp.raise_for_status()
    items: list[SearchResultItem] = []
    for row in resp.json().get("data") or []:
        title = (row.get("title") or "").strip()
        if not title:
            continue
        ext = row.get("externalIds") or {}
        if ext.get("ArXiv"):
            aid = str(ext["ArXiv"])
            pid, url = f"arxiv:{aid}", f"https://arxiv.org/abs/{aid}"
        elif ext.get("DOI"):
            doi = str(ext["DOI"])
            pid, url = f"doi:{doi.lower()}", f"https://doi.org/{doi}"
        else:
            s2_id = row.get("paperId") or ""
            pid, url = f"s2:{s2_id}", f"https://www.semanticscholar.org/paper/{s2_id}"

        oa_pdf = (row.get("openAccessPdf") or {}).get("url")
        items.append(
            SearchResultItem(
                paper_id=pid,
                url=url,
                title=title,
                authors=[a.get("name") for a in (row.get("authors") or [])[:4] if a.get("name")],
                venue=row.get("venue") or None,
                year=row.get("year"),
                citation_count=int(row.get("citationCount") or 0),
                has_oa_pdf=bool(oa_pdf or ext.get("ArXiv")),
            )
        )
    return items


async def _search_arxiv_atom(
    query: str, *, client: httpx.AsyncClient, user_agent: str, limit: int
) -> list[SearchResultItem]:
    resp = await client.get(
        ARXIV_API_URL,
        params={"search_query": f"all:{query}", "max_results": limit},
        headers={"User-Agent": user_agent},
        timeout=6.0,
    )
    resp.raise_for_status()
    root = ET.fromstring(resp.text)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    items: list[SearchResultItem] = []

    for entry in root.findall("atom:entry", ns):
        id_el = entry.find("atom:id", ns)
        title_el = entry.find("atom:title", ns)
        published_el = entry.find("atom:published", ns)
        if id_el is None or not id_el.text or title_el is None or not title_el.text:
            continue

        raw_id = id_el.text.strip().rsplit("/", 1)[-1]
        clean_id = re.sub(r"v\d+$", "", raw_id)
        title = " ".join(title_el.text.split())
        pub_raw = published_el.text[:4] if published_el is not None and published_el.text else ""
        year = int(pub_raw) if pub_raw.isdigit() else None
        authors = [
            name_el.text.strip()
            for a in entry.findall("atom:author", ns)[:4]
            if (name_el := a.find("atom:name", ns)) is not None and name_el.text
        ]
        items.append(
            SearchResultItem(
                paper_id=f"arxiv:{clean_id}",
                url=f"https://arxiv.org/abs/{clean_id}",
                title=title,
                authors=authors,
                venue="arXiv Preprint",
                year=year,
                citation_count=0,
                has_oa_pdf=True,
            )
        )
    return items


async def _search_crossref(
    query: str, *, client: httpx.AsyncClient, user_agent: str, limit: int
) -> list[SearchResultItem]:
    resp = await client.get(
        "https://api.crossref.org/works",
        params={"query": query, "rows": limit},
        headers={"User-Agent": user_agent, "Accept": "application/json"},
        timeout=6.0,
    )
    resp.raise_for_status()
    items: list[SearchResultItem] = []
    for row in (resp.json().get("message") or {}).get("items") or []:
        titles = row.get("title") or []
        doi = row.get("DOI")
        if not titles or not doi:
            continue
        venues = row.get("container-title") or []
        issued = (row.get("issued") or {}).get("date-parts") or []
        year = issued[0][0] if issued and isinstance(issued[0], list) and issued[0] and isinstance(issued[0][0], int) else None
        authors = [
            " ".join(p for p in [a.get("given"), a.get("family")] if p).strip()
            for a in (row.get("author") or [])[:4]
        ]
        items.append(
            SearchResultItem(
                paper_id=f"doi:{str(doi).lower()}",
                url=f"https://doi.org/{doi}",
                title=str(titles[0]).strip(),
                authors=[a for a in authors if a],
                venue=venues[0].strip() if venues else None,
                year=year,
                citation_count=int(row.get("is-referenced-by-count") or 0),
                has_oa_pdf=False,
            )
        )
    return items


async def search_openalex_papers(
    query: str,
    *,
    client: httpx.AsyncClient,
    user_agent: str = "PaperSpec/0.1",
    limit: int = 8,
) -> list[SearchResultItem]:
    """Search papers by title/keyword across OpenAlex with Semantic Scholar and ArXiv/Crossref fallbacks."""
    clean_q = query.strip()
    clamped = max(1, min(12, limit))
    if len(clean_q) < 2:
        return []

    cache_key = (clean_q.lower(), clamped)
    now = time.monotonic()
    cached = _SEARCH_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return cached[1]

    items: list[SearchResultItem] = []

    # 1. OpenAlex primary search
    try:
        resp = await client.get(
            f"{OPENALEX_BASE}/works",
            params={
                "search": clean_q,
                "per-page": clamped,
                "select": "id,doi,ids,title,publication_year,type,authorships,primary_location,cited_by_count,open_access",
            },
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=5.0,
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        items = [it for w in results if (it := _work_to_search_item(w)) is not None]
    except (httpx.HTTPError, ValueError):
        items = []

    # 2. Semantic Scholar fallback
    if not items:
        try:
            items = await _search_semantic_scholar(
                clean_q, client=client, user_agent=user_agent, limit=clamped
            )
        except (httpx.HTTPError, ValueError):
            items = []

    # 3. ArXiv Atom + Crossref fallback (handles OpenAlex/S2 429 rate limits reliably)
    if not items:
        arxiv_items: list[SearchResultItem] = []
        crossref_items: list[SearchResultItem] = []
        try:
            arxiv_items = await _search_arxiv_atom(
                clean_q, client=client, user_agent=user_agent, limit=max(2, clamped // 2)
            )
        except (httpx.HTTPError, ET.ParseError):
            pass
        if len(arxiv_items) < clamped:
            try:
                crossref_items = await _search_crossref(
                    clean_q,
                    client=client,
                    user_agent=user_agent,
                    limit=clamped - len(arxiv_items),
                )
            except (httpx.HTTPError, ValueError):
                pass
        seen_ids: set[str] = set()
        for it in [*arxiv_items, *crossref_items]:
            if it.paper_id not in seen_ids:
                seen_ids.add(it.paper_id)
                items.append(it)

    if items:
        _SEARCH_CACHE[cache_key] = (now, items)
    return items
