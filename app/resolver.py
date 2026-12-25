"""Smart URL and Academic Identifier Resolver with HTML meta fallback."""

from dataclasses import dataclass, field
import re
from urllib.parse import parse_qs, unquote, urlparse
from bs4 import BeautifulSoup
import httpx

from app.ssrf import safe_fetch_html, validate_url_target

# Match new-style (YYMM.NNNNN) and old-style (hep-th/9901001) ArXiv IDs
_ARXIV_PATH_RE = re.compile(
    r"/(?:abs|pdf|html|e-print)/([a-z\-]+(?:\.[a-z\-]+)?/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?/?$",
    re.IGNORECASE,
)
_ARXIV_PREFIX_RE = re.compile(
    r"^arxiv:\s*([a-z\-]+(?:\.[a-z\-]+)?/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?$",
    re.IGNORECASE,
)
_DOI_RE = re.compile(r"(10\.\d{4,9}/[^\s?#\"'<>]+)", re.IGNORECASE)
_OPENREVIEW_RE = re.compile(r"openreview\.net/(?:forum|pdf)\b", re.IGNORECASE)
_PUBMED_RE = re.compile(r"pubmed\.ncbi\.nlm\.nih\.gov/(\d+)/?", re.IGNORECASE)
_ACL_RE = re.compile(r"aclanthology\.org/([A-Za-z0-9.\-]+?)(?:\.pdf)?/?$", re.IGNORECASE)
_S2_RE = re.compile(r"semanticscholar\.org/paper/(?:[^/]+/)?([a-f0-9]{40})", re.IGNORECASE)
_SCIENCEDIRECT_PII_RE = re.compile(
    r"sciencedirect\.com/science/article/(?:abs/)?pii/([A-Z0-9]+)", re.IGNORECASE
)
_JATS_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class HtmlMetaFallback:
    """Bibliographic hints extracted from <meta name='citation_*'> tags."""

    title: str | None = None
    authors: list[str] = field(default_factory=list)
    venue: str | None = None
    year: int | None = None
    publication_date: str | None = None
    abstract: str | None = None
    pdf_url: str | None = None


@dataclass
class ResolvedTarget:
    """Canonical identifier and lookup hints resolved from a user URL or ID."""

    paper_id: str
    canonical_url: str
    source_url: str
    doi: str | None = None
    arxiv_id: str | None = None
    openreview_id: str | None = None
    pmid: str | None = None
    s2_id: str | None = None
    openalex_id: str | None = None
    html_fallback: HtmlMetaFallback | None = None


def normalize_url_input(raw_input: str) -> str:
    """Normalize raw URL, bare DOI, or arXiv:ID input into a clean string."""
    text = raw_input.strip()
    if text.lower().startswith("doi:"):
        doi = text[4:].strip()
        return f"https://doi.org/{doi}"
    if _ARXIV_PREFIX_RE.match(text):
        arxiv_id = _ARXIV_PREFIX_RE.match(text).group(1)  # type: ignore[union-attr]
        return f"https://arxiv.org/abs/{arxiv_id}"
    if re.match(r"^10\.\d{4,9}/\S+$", text):
        return f"https://doi.org/{text}"
    return text


def _clean_doi(raw_doi: str) -> str:
    doi = unquote(raw_doi).strip().rstrip(".,;)")
    for suffix in ("/abstract", "/full", "/pdf", "/meta"):
        if doi.lower().endswith(suffix):
            doi = doi[: -len(suffix)]
    return doi


def extract_id_from_url(url: str) -> ResolvedTarget | None:
    """Synchronously extract canonical academic ID from known URL patterns."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    # 1. ArXiv
    if "arxiv.org" in host or "ar5iv.labs.arxiv.org" in host:
        match = _ARXIV_PATH_RE.search(path)
        if match:
            arxiv_id = match.group(1)
            return ResolvedTarget(
                paper_id=f"arxiv:{arxiv_id}",
                canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                source_url=url,
                arxiv_id=arxiv_id,
                doi=f"10.48550/arXiv.{arxiv_id}",
            )

    # 2. OpenReview
    if _OPENREVIEW_RE.search(url):
        qs = parse_qs(parsed.query)
        or_id = qs.get("id", [None])[0]
        if or_id:
            return ResolvedTarget(
                paper_id=f"openreview:{or_id}",
                canonical_url=f"https://openreview.net/forum?id={or_id}",
                source_url=url,
                openreview_id=or_id,
            )

    # 3. PubMed
    pm_match = _PUBMED_RE.search(url)
    if pm_match:
        pmid = pm_match.group(1)
        return ResolvedTarget(
            paper_id=f"pmid:{pmid}",
            canonical_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            source_url=url,
            pmid=pmid,
        )

    # 4. ACL Anthology -> DOIs are 10.18653/v1/<id>
    acl_match = _ACL_RE.search(url)
    if acl_match:
        acl_id = acl_match.group(1)
        doi = f"10.18653/v1/{acl_id}"
        return ResolvedTarget(
            paper_id=f"doi:{doi.lower()}",
            canonical_url=f"https://aclanthology.org/{acl_id}/",
            source_url=url,
            doi=doi,
        )

    # 5. Semantic Scholar SHA paper URL
    s2_match = _S2_RE.search(url)
    if s2_match:
        s2_id = s2_match.group(1).lower()
        return ResolvedTarget(
            paper_id=f"s2:{s2_id}",
            canonical_url=url,
            source_url=url,
            s2_id=s2_id,
        )

    # 6. Direct DOI in URL (doi.org, dl.acm.org/doi, springer, tandfonline, etc.)
    doi_match = _DOI_RE.search(url)
    if doi_match:
        doi = _clean_doi(doi_match.group(1))
        if doi.lower().startswith("10.48550/arxiv."):
            arxiv_id = re.sub(r"^10\.48550/arxiv\.", "", doi, flags=re.IGNORECASE)
            return ResolvedTarget(
                paper_id=f"arxiv:{arxiv_id}",
                canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                source_url=url,
                arxiv_id=arxiv_id,
                doi=doi,
            )
        return ResolvedTarget(
            paper_id=f"doi:{doi.lower()}",
            canonical_url=f"https://doi.org/{doi}",
            source_url=url,
            doi=doi,
        )

    return None


def parse_citation_meta_tags(html: str, page_url: str) -> tuple[str | None, str | None, str | None, HtmlMetaFallback]:
    """Parse Google Scholar / Highwire Press <meta name='citation_*'> tags from HTML."""
    soup = BeautifulSoup(html, "lxml")

    def get_meta(*names: str) -> str | None:
        for name in names:
            tag = soup.find("meta", attrs={"name": re.compile(f"^{re.escape(name)}$", re.I)})
            if tag and tag.get("content"):
                return str(tag["content"]).strip()
            prop = soup.find("meta", attrs={"property": re.compile(f"^{re.escape(name)}$", re.I)})
            if prop and prop.get("content"):
                return str(prop["content"]).strip()
        return None

    def get_all_meta(name: str) -> list[str]:
        tags = soup.find_all("meta", attrs={"name": re.compile(f"^{re.escape(name)}$", re.I)})
        return [str(t["content"]).strip() for t in tags if t.get("content")]

    doi = get_meta("citation_doi", "dc.identifier", "DC.Identifier")
    if doi:
        doi_match = _DOI_RE.search(doi)
        doi = _clean_doi(doi_match.group(1)) if doi_match else None

    arxiv_id = get_meta("citation_arxiv_id")
    pmid = get_meta("citation_pmid")

    pub_date = get_meta("citation_publication_date", "citation_date", "dc.date")
    year: int | None = None
    if pub_date:
        yr_match = re.search(r"\b(19\d{2}|20\d{2})\b", pub_date)
        if yr_match:
            year = int(yr_match.group(1))

    title = get_meta("citation_title", "og:title", "dc.title")
    if not title and soup.title and soup.title.string:
        title = soup.title.string.strip()

    fallback = HtmlMetaFallback(
        title=title,
        authors=get_all_meta("citation_author"),
        venue=get_meta("citation_journal_title", "citation_conference_title"),
        year=year,
        publication_date=pub_date,
        abstract=get_meta("citation_abstract", "description", "og:description"),
        pdf_url=get_meta("citation_pdf_url"),
    )
    return doi, arxiv_id, pmid, fallback


def _strip_jats(raw_abstract: str | None) -> str | None:
    if not raw_abstract:
        return None
    cleaned = " ".join(_JATS_TAG_RE.sub(" ", raw_abstract).split()).strip()
    return cleaned or None


def _crossref_item_to_fallback(item: dict) -> HtmlMetaFallback:
    titles = item.get("title") or []
    venues = item.get("container-title") or []
    authors: list[str] = []
    for a in (item.get("author") or [])[:25]:
        full = " ".join(p for p in [a.get("given"), a.get("family")] if p).strip()
        if full:
            authors.append(full)

    year: int | None = None
    pub_date: str | None = None
    issued = (item.get("issued") or {}).get("date-parts") or []
    if issued and isinstance(issued[0], list) and issued[0]:
        parts = issued[0]
        year = int(parts[0]) if isinstance(parts[0], int) else None
        if len(parts) >= 3:
            pub_date = f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d}"
        elif year is not None:
            pub_date = str(year)

    return HtmlMetaFallback(
        title=titles[0].strip() if titles else None,
        authors=authors,
        venue=venues[0].strip() if venues else None,
        year=year,
        publication_date=pub_date,
        abstract=_strip_jats(item.get("abstract")),
    )


async def _resolve_via_academic_apis(
    url: str,
    *,
    pii: str | None = None,
    client: httpx.AsyncClient,
    user_agent: str,
) -> ResolvedTarget | None:
    """Resolve blocked/unknown publisher URLs via Crossref, OpenAlex, and Semantic Scholar APIs."""
    headers = {"User-Agent": user_agent, "Accept": "application/json"}

    # 1. Crossref alternative-id (resolves Elsevier/ScienceDirect PII -> DOI reliably)
    if pii:
        try:
            cr_resp = await client.get(
                "https://api.crossref.org/works",
                params={"filter": f"alternative-id:{pii}", "rows": 1},
                headers=headers,
                timeout=6.0,
            )
            if cr_resp.status_code == 200:
                items = (cr_resp.json().get("message") or {}).get("items") or []
                if items and items[0].get("DOI"):
                    doi = _clean_doi(str(items[0]["DOI"]))
                    return ResolvedTarget(
                        paper_id=f"doi:{doi.lower()}",
                        canonical_url=f"https://doi.org/{doi}",
                        source_url=url,
                        doi=doi,
                        html_fallback=_crossref_item_to_fallback(items[0]),
                    )
        except (httpx.HTTPError, ValueError):
            pass

    # 2. OpenAlex landing_page_url lookup
    base_no_query = url.split("?", 1)[0].split("#", 1)[0]
    landing_candidates = list(dict.fromkeys([url, base_no_query, base_no_query.rstrip("/")]))
    for candidate in landing_candidates:
        try:
            oa_resp = await client.get(
                "https://api.openalex.org/works",
                params={
                    "filter": f"locations.landing_page_url:{candidate}",
                    "select": "id,doi,ids",
                    "per-page": 1,
                },
                headers=headers,
                timeout=6.0,
            )
            if oa_resp.status_code == 200:
                results = oa_resp.json().get("results") or []
                if results:
                    work = results[0]
                    oa_raw = str(work.get("id") or "")
                    oa_id = oa_raw.rsplit("/", 1)[-1] if oa_raw else None
                    doi_raw = work.get("doi")
                    if isinstance(doi_raw, str) and doi_raw:
                        doi = _clean_doi(doi_raw.replace("https://doi.org/", ""))
                        return ResolvedTarget(
                            paper_id=f"doi:{doi.lower()}",
                            canonical_url=f"https://doi.org/{doi}",
                            source_url=url,
                            doi=doi,
                            openalex_id=oa_id,
                        )
                    if oa_id:
                        return ResolvedTarget(
                            paper_id=f"openalex:{oa_id}",
                            canonical_url=f"https://openalex.org/{oa_id}",
                            source_url=url,
                            openalex_id=oa_id,
                        )
        except (httpx.HTTPError, ValueError):
            continue

    # 3. Semantic Scholar URL lookup
    try:
        s2_resp = await client.get(
            f"https://api.semanticscholar.org/graph/v1/paper/URL:{base_no_query}",
            params={"fields": "title,externalIds,year,venue,abstract,authors"},
            headers=headers,
            timeout=6.0,
        )
        if s2_resp.status_code == 200:
            data = s2_resp.json()
            ext = data.get("externalIds") or {}
            fb = HtmlMetaFallback(
                title=data.get("title"),
                authors=[a.get("name") for a in (data.get("authors") or []) if a.get("name")][:25],
                venue=data.get("venue"),
                year=data.get("year"),
                abstract=data.get("abstract"),
            )
            if ext.get("DOI"):
                doi = _clean_doi(str(ext["DOI"]))
                return ResolvedTarget(
                    paper_id=f"doi:{doi.lower()}",
                    canonical_url=f"https://doi.org/{doi}",
                    source_url=url,
                    doi=doi,
                    html_fallback=fb,
                )
            if ext.get("ArXiv"):
                arxiv_id = str(ext["ArXiv"])
                return ResolvedTarget(
                    paper_id=f"arxiv:{arxiv_id}",
                    canonical_url=f"https://arxiv.org/abs/{arxiv_id}",
                    source_url=url,
                    arxiv_id=arxiv_id,
                    doi=f"10.48550/arXiv.{arxiv_id}",
                    html_fallback=fb,
                )
            if ext.get("PubMed"):
                pmid = str(ext["PubMed"])
                return ResolvedTarget(
                    paper_id=f"pmid:{pmid}",
                    canonical_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    source_url=url,
                    pmid=pmid,
                    html_fallback=fb,
                )
    except (httpx.HTTPError, ValueError):
        pass

    return None


async def resolve_paper_input(
    raw_input: str,
    *,
    client: httpx.AsyncClient,
    user_agent: str = "PaperSpec/0.1",
) -> ResolvedTarget:
    """Resolve any paper URL, DOI, or ArXiv ID into a canonical target."""
    normalized = normalize_url_input(raw_input)
    await validate_url_target(normalized)

    direct = extract_id_from_url(normalized)
    if direct:
        return direct

    # ScienceDirect PII URLs -> resolve via Crossref/OpenAlex/S2 first (Elsevier blocks HTML bots)
    sd_match = _SCIENCEDIRECT_PII_RE.search(normalized)
    if sd_match:
        api_target = await _resolve_via_academic_apis(
            normalized, pii=sd_match.group(1), client=client, user_agent=user_agent
        )
        if api_target:
            return api_target

    # Unknown link: SSRF-safe HTML fetch & <meta name="citation_*"> extraction
    try:
        final_url, html = await safe_fetch_html(normalized, client=client, user_agent=user_agent)
    except httpx.HTTPStatusError as exc:
        api_target = await _resolve_via_academic_apis(
            normalized, client=client, user_agent=user_agent
        )
        if api_target:
            return api_target
        status = exc.response.status_code
        if status in (401, 403, 429):
            raise LookupError(
                f"Publisher blocked automated HTML access (HTTP {status}) and no matching record "
                "was found in Crossref, OpenAlex, or Semantic Scholar. Try pasting the paper's DOI or ArXiv URL instead."
            ) from exc
        raise
    except httpx.HTTPError:
        api_target = await _resolve_via_academic_apis(
            normalized, client=client, user_agent=user_agent
        )
        if api_target:
            return api_target
        raise

    # Redirects might have landed on a known pattern (e.g. doi.org -> publisher or vice versa)
    redirected_match = extract_id_from_url(final_url)
    doi, arxiv_id, pmid, html_fallback = parse_citation_meta_tags(html, final_url)

    if arxiv_id:
        clean_arxiv = arxiv_id.removeprefix("arXiv:").strip()
        return ResolvedTarget(
            paper_id=f"arxiv:{clean_arxiv}",
            canonical_url=f"https://arxiv.org/abs/{clean_arxiv}",
            source_url=normalized,
            arxiv_id=clean_arxiv,
            doi=doi or f"10.48550/arXiv.{clean_arxiv}",
            html_fallback=html_fallback,
        )

    if doi:
        return ResolvedTarget(
            paper_id=f"doi:{doi.lower()}",
            canonical_url=f"https://doi.org/{doi}",
            source_url=normalized,
            doi=doi,
            pmid=pmid,
            html_fallback=html_fallback,
        )

    if pmid:
        return ResolvedTarget(
            paper_id=f"pmid:{pmid}",
            canonical_url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            source_url=normalized,
            pmid=pmid,
            html_fallback=html_fallback,
        )

    if redirected_match:
        redirected_match.source_url = normalized
        redirected_match.html_fallback = html_fallback
        return redirected_match

    # Fallback URL-keyed identifier when page has title/metadata without DOI
    return ResolvedTarget(
        paper_id=f"url:{final_url}",
        canonical_url=final_url,
        source_url=normalized,
        html_fallback=html_fallback,
    )
