"""Ground-truth metadata retrieval (OpenAlex, ArXiv Atom, OpenReview v2) and deterministic impact scoring."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import re
import xml.etree.ElementTree as ET
import httpx

from app.resolver import ResolvedTarget
from app.schemas import ImpactMetrics, ImpactTier, PaperMetadata, YearCount

OPENALEX_BASE = "https://api.openalex.org"
ARXIV_API_URL = "https://export.arxiv.org/api/query"
OPENREVIEW_API_URL = "https://api2.openreview.net/notes"

OPENALEX_SELECT = (
    "id,doi,ids,title,publication_year,publication_date,type,authorships,"
    "primary_location,best_oa_location,cited_by_count,counts_by_year,fwci,topics,primary_topic,"
    "open_access,abstract_inverted_index,referenced_works"
)


@dataclass
class GroundTruthPaper:
    """Intermediate bundle containing verified metadata, metrics, and raw OpenAlex graph links."""

    paper_id: str
    canonical_url: str
    source_url: str
    metadata: PaperMetadata
    impact_metrics: ImpactMetrics
    openalex_id: str | None = None
    referenced_work_ids: list[str] = field(default_factory=list)
    primary_topic_id: str | None = None


def short_openalex_id(raw_id: str | None) -> str | None:
    """Normalize 'https://openalex.org/W123' -> 'W123'."""
    if not raw_id:
        return None
    tail = raw_id.rstrip("/").rsplit("/", 1)[-1]
    return tail if re.match(r"^[WTASCI]\d+$", tail) else None


def work_canonical_id_and_url(work: dict) -> tuple[str, str]:
    """Derive canonical PaperSpec paper_id and primary URL from an OpenAlex work dict."""
    oa_id = short_openalex_id(work.get("id")) or "unknown"
    ids = work.get("ids") or {}
    doi = work.get("doi") or ids.get("doi")
    if isinstance(doi, str) and doi:
        clean_doi = doi.replace("https://doi.org/", "")
        if clean_doi.lower().startswith("10.48550/arxiv."):
            arxiv_id = re.sub(r"^10\.48550/arxiv\.", "", clean_doi, flags=re.IGNORECASE)
            return f"arxiv:{arxiv_id}", f"https://arxiv.org/abs/{arxiv_id}"
        return f"doi:{clean_doi.lower()}", f"https://doi.org/{clean_doi}"

    if isinstance(ids.get("arxiv"), str) and ids["arxiv"]:
        arxiv_id = ids["arxiv"].rsplit("/", 1)[-1]
        return f"arxiv:{arxiv_id}", f"https://arxiv.org/abs/{arxiv_id}"

    return f"openalex:{oa_id}", f"https://openalex.org/{oa_id}"


def reconstruct_abstract(inverted_index: dict[str, list[int]] | None) -> str | None:
    """Reconstruct plain-text abstract from OpenAlex's inverted index format."""
    if not inverted_index or not isinstance(inverted_index, dict):
        return None

    positions: list[tuple[int, str]] = []
    for token, indices in inverted_index.items():
        if not isinstance(indices, list):
            continue
        for pos in indices:
            if isinstance(pos, int) and pos >= 0:
                positions.append((pos, token))

    if not positions:
        return None

    positions.sort(key=lambda item: item[0])
    text = " ".join(token for _, token in positions).strip()
    return text or None


def compute_age_years(
    publication_date: str | None,
    year: int | None,
    *,
    now: datetime | None = None,
) -> tuple[float, float]:
    """Return (raw_age_years, floored_age_years) using UTC today."""
    ref = now or datetime.now(timezone.utc)
    pub_dt: datetime | None = None

    if publication_date:
        for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
            try:
                pub_dt = datetime.strptime(publication_date[:10], fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue

    if pub_dt is None and year is not None:
        pub_dt = datetime(year, 7, 1, tzinfo=timezone.utc)

    if pub_dt is None:
        return 1.0, 1.0

    days = max(0.0, (ref - pub_dt).total_seconds() / 86400.0)
    raw_years = days / 365.25
    return round(raw_years, 2), round(max(0.5, raw_years), 2)


def compute_impact_metrics(
    *,
    citation_count: int,
    publication_date: str | None,
    year: int | None,
    fwci: float | None = None,
    counts_by_year: list[YearCount] | None = None,
    now: datetime | None = None,
) -> ImpactMetrics:
    """Compute deterministic citation velocity, score (0-100), and impact tier."""
    raw_age, floored_age = compute_age_years(publication_date, year, now=now)
    velocity = round(citation_count / floored_age, 2)

    # Log-scaled deterministic impact score (0..100)
    vel_score = min(50.0, math.log1p(velocity) * 11.5)
    total_score = min(35.0, math.log1p(citation_count) * 4.6)
    fwci_bonus = min(15.0, (fwci or 0.0) * 3.0) if fwci and fwci > 0 else 0.0
    score = max(0, min(100, round(vel_score + total_score + fwci_bonus)))

    tier: ImpactTier
    if raw_age < 0.5 and citation_count < 5:
        tier = "Early Preprint"
    elif score >= 80 or citation_count >= 500:
        tier = "Seminal"
    elif score >= 50 or (fwci is not None and fwci >= 3.0):
        tier = "High-Impact"
    else:
        tier = "Emerging"

    return ImpactMetrics(
        citation_count=citation_count,
        citations_per_year=velocity,
        fwci=round(fwci, 2) if fwci is not None else None,
        computed_impact_score=score,
        impact_tier=tier,
        age_years=floored_age,
        counts_by_year=counts_by_year or [],
    )


def _extract_openalex_authors(authorships: list[dict]) -> tuple[list[str], list[str]]:
    authors: list[str] = []
    affiliations: list[str] = []
    seen_affs: set[str] = set()

    for entry in authorships[:25]:
        author_obj = entry.get("author") or {}
        name = author_obj.get("display_name")
        if name:
            authors.append(name)
        for inst in entry.get("institutions") or []:
            inst_name = inst.get("display_name")
            if inst_name and inst_name not in seen_affs:
                seen_affs.add(inst_name)
                affiliations.append(inst_name)

    return authors, affiliations[:10]


def _extract_openalex_venue(work: dict) -> str | None:
    loc = work.get("primary_location") or {}
    source = loc.get("source") or {}
    return source.get("display_name") or work.get("type")


def _looks_like_html_landing(url: str) -> bool:
    lower = url.lower()
    return (
        lower.endswith(".html")
        or lower.endswith(".htm")
        or "/abs/" in lower
        or "openreview.net/forum" in lower
    )


def _extract_oa_pdf(work: dict, *, arxiv_id: str | None = None) -> str | None:
    best_oa = work.get("best_oa_location") or {}
    loc = work.get("primary_location") or {}
    oa = work.get("open_access") or {}

    for candidate in (best_oa.get("pdf_url"), loc.get("pdf_url")):
        if isinstance(candidate, str) and candidate:
            return candidate

    if arxiv_id:
        return f"https://arxiv.org/pdf/{arxiv_id}.pdf"

    oa_url = oa.get("oa_url")
    if isinstance(oa_url, str) and oa_url:
        if "openreview.net/forum" in oa_url:
            return oa_url.replace("openreview.net/forum", "openreview.net/pdf")
        if not _looks_like_html_landing(oa_url):
            return oa_url
        return oa_url

    return None


async def _fetch_openalex_work(
    target: ResolvedTarget,
    *,
    client: httpx.AsyncClient,
    user_agent: str,
) -> dict | None:
    candidates: list[str] = []
    if target.doi:
        candidates.append(f"{OPENALEX_BASE}/works/https://doi.org/{target.doi}")
    if target.arxiv_id:
        candidates.append(f"{OPENALEX_BASE}/works/https://arxiv.org/abs/{target.arxiv_id}")
    if target.pmid:
        candidates.append(f"{OPENALEX_BASE}/works/pmid:{target.pmid}")
    if target.openalex_id:
        candidates.append(f"{OPENALEX_BASE}/works/{target.openalex_id}")

    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    for url in candidates:
        try:
            resp = await client.get(
                url,
                params={"select": OPENALEX_SELECT},
                headers=headers,
                timeout=6.0,
            )
            if resp.status_code == 200:
                return resp.json()
        except httpx.HTTPError:
            continue

    return None


async def fetch_arxiv_atom(
    arxiv_id: str,
    *,
    client: httpx.AsyncClient,
    user_agent: str,
) -> PaperMetadata | None:
    """Fetch metadata & abstract directly from ArXiv Atom API for fresh preprints."""
    try:
        resp = await client.get(
            ARXIV_API_URL,
            params={"id_list": arxiv_id},
            headers={"User-Agent": user_agent},
            timeout=6.0,
        )
        resp.raise_for_status()
    except httpx.HTTPError:
        return None

    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError:
        return None

    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entry = root.find("atom:entry", ns)
    if entry is None:
        return None

    title_el = entry.find("atom:title", ns)
    summary_el = entry.find("atom:summary", ns)
    published_el = entry.find("atom:published", ns)

    title = " ".join((title_el.text or "").split()) if title_el is not None else ""
    if not title:
        return None

    abstract = " ".join((summary_el.text or "").split()) if summary_el is not None else None
    pub_raw = published_el.text[:10] if published_el is not None and published_el.text else None
    year = int(pub_raw[:4]) if pub_raw and pub_raw[:4].isdigit() else None

    authors: list[str] = []
    for author_el in entry.findall("atom:author", ns):
        name_el = author_el.find("atom:name", ns)
        if name_el is not None and name_el.text:
            authors.append(name_el.text.strip())

    topics = [
        cat.attrib["term"]
        for cat in entry.findall("atom:category", ns)
        if "term" in cat.attrib
    ]

    return PaperMetadata(
        title=title,
        authors=authors,
        affiliations=[],
        venue="arXiv Preprint",
        year=year,
        publication_date=pub_raw,
        abstract=abstract,
        topics=topics[:5],
        open_access_pdf=f"https://arxiv.org/pdf/{arxiv_id}.pdf",
        doi=f"10.48550/arXiv.{arxiv_id}",
        arxiv_id=arxiv_id,
        source_provider="arxiv",
    )


async def fetch_openreview_note(
    note_id: str,
    *,
    client: httpx.AsyncClient,
    user_agent: str,
) -> PaperMetadata | None:
    """Fetch metadata & abstract from OpenReview API v2."""
    try:
        resp = await client.get(
            OPENREVIEW_API_URL,
            params={"id": note_id},
            headers={"User-Agent": user_agent},
            timeout=6.0,
        )
        resp.raise_for_status()
        notes = resp.json().get("notes") or []
    except (httpx.HTTPError, ValueError):
        return None

    if not notes:
        return None

    note = notes[0]
    content = note.get("content") or {}

    def unwrap(field_name: str):
        val = content.get(field_name)
        if isinstance(val, dict) and "value" in val:
            return val["value"]
        return val

    title = unwrap("title")
    if not title:
        return None

    authors = unwrap("authors") or []
    abstract = unwrap("abstract")
    venue = unwrap("venue") or unwrap("venueid") or "OpenReview"
    cdate_ms = note.get("pdate") or note.get("cdate")
    pub_date: str | None = None
    year: int | None = None
    if isinstance(cdate_ms, (int, float)):
        dt = datetime.fromtimestamp(cdate_ms / 1000.0, tz=timezone.utc)
        pub_date = dt.strftime("%Y-%m-%d")
        year = dt.year

    pdf_path = unwrap("pdf")
    pdf_url = (
        f"https://openreview.net{pdf_path}"
        if isinstance(pdf_path, str) and pdf_path.startswith("/")
        else f"https://openreview.net/pdf?id={note_id}"
    )

    return PaperMetadata(
        title=str(title).strip(),
        authors=[str(a) for a in authors][:25],
        affiliations=[],
        venue=str(venue),
        year=year,
        publication_date=pub_date,
        abstract=str(abstract).strip() if abstract else None,
        topics=[str(k) for k in (unwrap("keywords") or [])][:5],
        open_access_pdf=pdf_url,
        source_provider="openreview",
    )


async def fetch_ground_truth_paper(
    target: ResolvedTarget,
    *,
    client: httpx.AsyncClient,
    user_agent: str = "PaperSpec/0.1",
) -> GroundTruthPaper:
    """Resolve verified metadata and impact metrics from OpenAlex with fallbacks."""
    work = await _fetch_openalex_work(target, client=client, user_agent=user_agent)

    if work:
        oa_id = short_openalex_id(work.get("id"))
        abstract = reconstruct_abstract(work.get("abstract_inverted_index"))
        authors, affiliations = _extract_openalex_authors(work.get("authorships") or [])
        topics = [
            t["display_name"]
            for t in (work.get("topics") or [])[:5]
            if isinstance(t, dict) and t.get("display_name")
        ]
        primary_topic = work.get("primary_topic") or {}
        primary_topic_id = short_openalex_id(primary_topic.get("id"))

        # Supplement missing abstract from ArXiv / OpenReview / HTML meta / Crossref if needed
        if not abstract and target.arxiv_id:
            arxiv_meta = await fetch_arxiv_atom(target.arxiv_id, client=client, user_agent=user_agent)
            if arxiv_meta and arxiv_meta.abstract:
                abstract = arxiv_meta.abstract
        if not abstract and target.openreview_id:
            or_meta = await fetch_openreview_note(target.openreview_id, client=client, user_agent=user_agent)
            if or_meta and or_meta.abstract:
                abstract = or_meta.abstract
        if not abstract and target.html_fallback and target.html_fallback.abstract:
            abstract = target.html_fallback.abstract
        if not abstract and (work.get("doi") or target.doi):
            doi_lookup = str(work.get("doi") or target.doi).replace("https://doi.org/", "")
            try:
                s2_resp = await client.get(
                    f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi_lookup}",
                    params={"fields": "abstract"},
                    headers={"User-Agent": user_agent, "Accept": "application/json"},
                    timeout=4.0,
                )
                if s2_resp.status_code == 200:
                    s2_abs = s2_resp.json().get("abstract")
                    if isinstance(s2_abs, str) and s2_abs.strip():
                        abstract = s2_abs.strip()
            except (httpx.HTTPError, ValueError):
                pass

        counts_by_year = [
            YearCount(year=item["year"], cited_by_count=item["cited_by_count"])
            for item in (work.get("counts_by_year") or [])
            if isinstance(item, dict) and "year" in item and "cited_by_count" in item
        ]
        counts_by_year.sort(key=lambda c: c.year, reverse=True)

        pub_date = work.get("publication_date")
        year = work.get("publication_year")
        cited_by_count = int(work.get("cited_by_count") or 0)
        fwci = work.get("fwci")

        doi_raw = work.get("doi") or target.doi
        clean_doi = doi_raw.replace("https://doi.org/", "") if isinstance(doi_raw, str) else None
        ids_obj = work.get("ids") or {}
        arxiv_id = target.arxiv_id
        if not arxiv_id and isinstance(ids_obj.get("arxiv"), str):
            arxiv_id = ids_obj["arxiv"].rsplit("/", 1)[-1]

        oa_pdf = _extract_oa_pdf(work, arxiv_id=arxiv_id)

        metadata = PaperMetadata(
            title=work.get("title") or "Untitled Paper",
            authors=authors,
            affiliations=affiliations,
            venue=_extract_openalex_venue(work),
            year=year,
            publication_date=pub_date,
            abstract=abstract,
            topics=topics,
            open_access_pdf=oa_pdf,
            doi=clean_doi,
            arxiv_id=arxiv_id,
            openalex_id=oa_id,
            source_provider="openalex",
        )
        metrics = compute_impact_metrics(
            citation_count=cited_by_count,
            publication_date=pub_date,
            year=year,
            fwci=float(fwci) if isinstance(fwci, (int, float)) else None,
            counts_by_year=counts_by_year,
        )
        ref_ids = [
            sid
            for ref in (work.get("referenced_works") or [])
            if (sid := short_openalex_id(ref)) is not None
        ]

        return GroundTruthPaper(
            paper_id=target.paper_id,
            canonical_url=target.canonical_url,
            source_url=target.source_url,
            metadata=metadata,
            impact_metrics=metrics,
            openalex_id=oa_id,
            referenced_work_ids=ref_ids,
            primary_topic_id=primary_topic_id,
        )

    # Fallback 1: ArXiv Atom API (brand-new preprints not yet in OpenAlex)
    if target.arxiv_id:
        arxiv_meta = await fetch_arxiv_atom(target.arxiv_id, client=client, user_agent=user_agent)
        if arxiv_meta:
            metrics = compute_impact_metrics(
                citation_count=0,
                publication_date=arxiv_meta.publication_date,
                year=arxiv_meta.year,
            )
            return GroundTruthPaper(
                paper_id=target.paper_id,
                canonical_url=target.canonical_url,
                source_url=target.source_url,
                metadata=arxiv_meta,
                impact_metrics=metrics,
            )

    # Fallback 2: OpenReview v2 API
    if target.openreview_id:
        or_meta = await fetch_openreview_note(target.openreview_id, client=client, user_agent=user_agent)
        if or_meta:
            metrics = compute_impact_metrics(
                citation_count=0,
                publication_date=or_meta.publication_date,
                year=or_meta.year,
            )
            return GroundTruthPaper(
                paper_id=target.paper_id,
                canonical_url=target.canonical_url,
                source_url=target.source_url,
                metadata=or_meta,
                impact_metrics=metrics,
            )

    # Fallback 3: HTML <meta name="citation_*"> tags
    if target.html_fallback and target.html_fallback.title:
        fb = target.html_fallback
        meta = PaperMetadata(
            title=fb.title,
            authors=fb.authors,
            affiliations=[],
            venue=fb.venue,
            year=fb.year,
            publication_date=fb.publication_date,
            abstract=fb.abstract,
            topics=[],
            open_access_pdf=fb.pdf_url,
            doi=target.doi,
            arxiv_id=target.arxiv_id,
            source_provider="html_meta",
        )
        metrics = compute_impact_metrics(
            citation_count=0,
            publication_date=fb.publication_date,
            year=fb.year,
        )
        return GroundTruthPaper(
            paper_id=target.paper_id,
            canonical_url=target.canonical_url,
            source_url=target.source_url,
            metadata=meta,
            impact_metrics=metrics,
        )

    raise LookupError(f"Could not retrieve academic metadata for {target.source_url}")
