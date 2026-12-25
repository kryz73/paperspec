"""Open-Access PDF full-text extraction (PyMuPDF) and grounded Deep Analysis."""

import asyncio
from urllib.parse import urljoin
import httpx

from app.analyzer import generate_structured_json
from app.resolver import parse_citation_meta_tags
from app.schemas import DeepAnalysis, DeepExtraction, PaperCard
from app.ssrf import UnsafeURLError, safe_fetch_html, safe_fetch_pdf


def extract_pdf_text(
    pdf_bytes: bytes,
    *,
    max_pages: int = 14,
    max_chars: int = 28_000,
) -> tuple[str, int]:
    """Extract clean normalized text from up to max_pages of a PDF using PyMuPDF."""
    import fitz  # pymupdf

    chunks: list[str] = []
    total_chars = 0
    pages_read = 0

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        page_limit = min(len(doc), max_pages)
        for idx in range(page_limit):
            raw_text = doc[idx].get_text("text")
            normalized = " ".join(raw_text.split())
            if not normalized:
                continue
            pages_read += 1
            remaining = max_chars - total_chars
            if remaining <= 0:
                break
            piece = normalized[:remaining]
            chunks.append(f"[Page {idx + 1}] {piece}")
            total_chars += len(piece)

    return "\n\n".join(chunks), pages_read


def _build_deep_prompt(card: PaperCard, extracted_text: str, pages_read: int) -> str:
    return f"""Extract concrete technical details from the full text (first {pages_read} pages) of this paper.

CRITICAL GROUNDING RULES:
1. Only extract datasets, hyperparameters, quantitative numbers, and limitations that appear EXPLICITLY in the paper text below.
2. Do NOT extrapolate or invent benchmark numbers. If something is not reported in the extracted pages, state "Not reported in extracted pages".
3. Quote exact metric names and numbers (e.g., BLEU, accuracy, F1, latency, parameter count) verbatim from the text.

PAPER: {card.metadata.title} ({card.metadata.venue or 'Unknown'}, {card.metadata.year or '?'})

FULL TEXT EXCERPT:
{extracted_text}
"""


def _candidate_pdf_urls(card: PaperCard) -> list[str]:
    """Build ordered list of candidate direct PDF URLs, preferring ArXiv/PDF links over HTML pages."""
    candidates: list[str] = []
    oa_pdf = card.metadata.open_access_pdf
    arxiv_id = card.metadata.arxiv_id

    if oa_pdf and not any(
        tok in oa_pdf.lower() for tok in (".html", ".htm", "/abs/", "openreview.net/forum")
    ):
        candidates.append(oa_pdf)
    if arxiv_id:
        candidates.append(f"https://arxiv.org/pdf/{arxiv_id}.pdf")
    if oa_pdf and "openreview.net/forum" in oa_pdf:
        candidates.append(oa_pdf.replace("openreview.net/forum", "openreview.net/pdf"))
    if oa_pdf and oa_pdf not in candidates:
        candidates.append(oa_pdf)

    return list(dict.fromkeys(candidates))


async def _download_pdf_with_html_upgrade(
    card: PaperCard,
    *,
    client: httpx.AsyncClient,
    user_agent: str,
) -> tuple[str, bytes]:
    candidates = _candidate_pdf_urls(card)
    if not candidates:
        raise LookupError("No open-access PDF URL is available for this paper.")

    last_exc: Exception | None = None
    for candidate in candidates:
        try:
            final_url, raw_bytes = await safe_fetch_pdf(
                candidate, client=client, timeout_seconds=15.0, user_agent=user_agent
            )
            if raw_bytes.startswith(b"%PDF"):
                return final_url, raw_bytes
        except UnsafeURLError as exc:
            # If the open-access URL is an HTML landing page, extract <meta name="citation_pdf_url">
            if "Unexpected content-type" in str(exc) and "html" in str(exc).lower():
                try:
                    page_url, html = await safe_fetch_html(
                        candidate, client=client, timeout_seconds=6.0, user_agent=user_agent
                    )
                    _, _, _, fb = parse_citation_meta_tags(html, page_url)
                    if fb.pdf_url:
                        resolved_pdf = urljoin(page_url, fb.pdf_url)
                        final_url, raw_bytes = await safe_fetch_pdf(
                            resolved_pdf,
                            client=client,
                            timeout_seconds=15.0,
                            user_agent=user_agent,
                        )
                        if raw_bytes.startswith(b"%PDF"):
                            return final_url, raw_bytes
                except Exception as inner_exc:
                    last_exc = inner_exc
                    continue
            last_exc = exc
        except httpx.HTTPError as exc:
            last_exc = exc

    if isinstance(last_exc, UnsafeURLError):
        raise last_exc
    if isinstance(last_exc, httpx.HTTPError):
        raise last_exc
    raise ValueError("Downloaded resource did not start with a valid PDF header.")


async def run_deep_pdf_analysis(
    card: PaperCard,
    *,
    client: httpx.AsyncClient,
    user_agent: str = "PaperSpec/0.1",
    timeout_seconds: float = 20.0,
) -> DeepAnalysis:
    """Download open-access PDF safely, extract text via PyMuPDF, and run Gemini DeepExtraction."""
    final_url, pdf_bytes = await _download_pdf_with_html_upgrade(
        card, client=client, user_agent=user_agent
    )

    extracted_text, pages_read = await asyncio.to_thread(extract_pdf_text, pdf_bytes)
    if len(extracted_text) < 200:
        raise ValueError("Could not extract readable text from the PDF (it may be scanned/image-only).")

    prompt = _build_deep_prompt(card, extracted_text, pages_read)
    extracted, model_used = await generate_structured_json(
        DeepExtraction, prompt, timeout_seconds=timeout_seconds
    )
    if not extracted or not model_used:
        raise RuntimeError(
            "Gemini extraction failed or GEMINI_API_KEY is not configured for Deep PDF analysis."
        )

    return DeepAnalysis(
        **extracted.model_dump(),
        extracted_pages=pages_read,
        extracted_chars=len(extracted_text),
        pdf_url=final_url,
        model_used=model_used,
    )
