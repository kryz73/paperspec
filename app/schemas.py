"""Pydantic v2 contracts for PaperSpec API, DB persistence, and Gemini JSON output."""

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field

ImpactTier = Literal["Early Preprint", "Emerging", "High-Impact", "Seminal"]
SourceProvider = Literal["openalex", "arxiv", "openreview", "html_meta"]
SupersededSignal = Literal["none", "active_followups", "likely_superseded"]
LineageFallbackMode = Literal["citation_graph", "same_topic_recent", "unavailable"]


class YearCount(BaseModel):
    """Citation count for a specific calendar year."""

    year: int
    cited_by_count: int


class PaperMetadata(BaseModel):
    """Verified bibliographic metadata from academic graph APIs or meta tags."""

    title: str
    authors: list[str] = Field(default_factory=list)
    affiliations: list[str] = Field(default_factory=list)
    venue: str | None = None
    year: int | None = None
    publication_date: str | None = None
    abstract: str | None = None
    topics: list[str] = Field(default_factory=list)
    open_access_pdf: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    openalex_id: str | None = None
    source_provider: SourceProvider = "openalex"


class ImpactMetrics(BaseModel):
    """Deterministic citation metrics computed from OpenAlex counts."""

    citation_count: int = 0
    citations_per_year: float = 0.0
    fwci: float | None = None
    computed_impact_score: int = Field(default=0, ge=0, le=100)
    impact_tier: ImpactTier = "Emerging"
    age_years: float = 0.5
    counts_by_year: list[YearCount] = Field(default_factory=list)


class LineageNode(BaseModel):
    """A single ancestor, descendant, or same-topic related paper."""

    paper_id: str
    openalex_id: str | None = None
    title: str
    authors: list[str] = Field(default_factory=list)
    venue: str | None = None
    year: int | None = None
    citation_count: int = 0
    citations_per_year: float = 0.0
    url: str
    relation: Literal["ancestor", "descendant", "related_topic"]
    signal: Literal["foundational", "extension", "potential_superseder", "same_topic"]
    reason: str


class CitationLineage(BaseModel):
    """Citation Lineage & Superseded-By Radar payload."""

    superseded_signal: SupersededSignal = "none"
    fallback_mode: LineageFallbackMode = "unavailable"
    ancestors: list[LineageNode] = Field(default_factory=list)
    descendants: list[LineageNode] = Field(default_factory=list)
    total_referenced_works: int = 0
    total_citing_works: int = 0


class GeminiExtraction(BaseModel):
    """Strict structured JSON schema enforced on Gemini output."""

    primary_field: str = Field(description="Concise primary academic discipline.")
    subfields: list[str] = Field(
        min_length=1,
        max_length=5,
        description="1 to 5 specific subfields derived strictly from abstract/topics.",
    )
    one_line_summary: str = Field(
        description="Clear single-sentence summary of the paper's core contribution."
    )
    problem_solved: str = Field(
        description="Specific technical or scientific gap addressed by this work."
    )
    methodology: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Key methods, architectures, datasets, or theoretical tools used.",
    )
    key_findings: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Main empirical or theoretical findings reported in the abstract.",
    )
    delta_vs_prior_art: str = Field(
        description=(
            "Grounded explanation of how this paper advances or differs from the "
            "retrieved ancestor papers, and any notable follow-ups or superseders."
        )
    )
    impact_rationale: str = Field(
        description=(
            "Grounded explanation citing the venue, publication age, real citation "
            "velocity, and technical novelty."
        )
    )


class AIAnalysis(GeminiExtraction):
    """AI extraction enriched with deterministic tier and grounding flags."""

    impact_tier: ImpactTier
    abstract_available: bool
    model_used: str


class DeepExtraction(BaseModel):
    """Strict structured JSON schema for full-text open-access PDF analysis."""

    datasets_and_benchmarks: list[str] = Field(
        min_length=1,
        max_length=8,
        description="Specific datasets, benchmarks, or evaluation corpora named in the paper.",
    )
    hyperparameters_and_setup: list[str] = Field(
        min_length=1,
        max_length=8,
        description="Key architectural hyperparameters, training setup, hardware, or experimental constraints.",
    )
    quantitative_results: list[str] = Field(
        min_length=1,
        max_length=8,
        description="Concrete reported metrics, scores, or speedup numbers verbatim from the paper text.",
    )
    limitations_and_caveats: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Explicitly stated limitations, failure modes, or scope constraints from the paper.",
    )
    reproducibility_notes: str = Field(
        description="Summary of code/data availability, compute budget, or assumptions stated in the text."
    )


class DeepAnalysis(DeepExtraction):
    """Full-text PDF extraction enriched with provenance metadata."""

    extracted_pages: int
    extracted_chars: int
    pdf_url: str
    model_used: str


class PaperCard(BaseModel):
    """Complete API response combining ground-truth facts, lineage, and AI synthesis."""

    paper_id: str
    canonical_url: str
    source_url: str
    metadata: PaperMetadata
    impact_metrics: ImpactMetrics
    lineage: CitationLineage
    ai_analysis: AIAnalysis | None = None
    deep_analysis: DeepAnalysis | None = None
    analysis_status: Literal["complete", "partial_no_llm"] = "complete"
    cached: bool = False
    updated_at: datetime


class AnalyzeRequest(BaseModel):
    """Request body for POST /api/analyze."""

    url: str = Field(min_length=4, max_length=2048)
    force_refresh: bool = False


class PaperSummary(BaseModel):
    """Compact summary item for the history sidebar."""

    paper_id: str
    title: str
    venue: str | None = None
    year: int | None = None
    citation_count: int = 0
    impact_tier: ImpactTier
    superseded_signal: SupersededSignal
    has_deep_analysis: bool = False
    updated_at: datetime


class SearchResultItem(BaseModel):
    """Autocomplete search result from OpenAlex title/keyword search."""

    paper_id: str
    url: str
    title: str
    authors: list[str] = Field(default_factory=list)
    venue: str | None = None
    year: int | None = None
    citation_count: int = 0
    has_oa_pdf: bool = False


class CompareRequest(BaseModel):
    """Request body for POST /api/compare."""

    paper_ids: list[str] = Field(min_length=2, max_length=4)


class GeminiComparison(BaseModel):
    """Grounded multi-paper synthesis comparing 2-4 papers."""

    executive_verdict: str = Field(
        description="High-level comparison highlighting how these papers relate or compete."
    )
    shared_ground: list[str] = Field(
        min_length=1,
        max_length=5,
        description="Common problem settings, datasets, or assumptions across the papers.",
    )
    key_tradeoffs: list[str] = Field(
        min_length=1,
        max_length=6,
        description="Concrete methodological, compute, or empirical tradeoffs between the papers.",
    )
    contradictions_or_gaps: list[str] = Field(
        min_length=1,
        max_length=5,
        description="Conflicting claims, incomparable metrics, or unresolved limitations.",
    )
    when_to_choose_each: list[str] = Field(
        min_length=2,
        max_length=4,
        description="One actionable guidance line per paper on when a practitioner should pick it.",
    )


class CompareResponse(BaseModel):
    """Comparison matrix payload returned by POST /api/compare."""

    papers: list[PaperCard]
    synthesis: GeminiComparison | None = None
    synthesis_model: str | None = None
