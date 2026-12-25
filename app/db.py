"""PostgreSQL persistence layer (cloud & local compatible) with graceful in-memory fallback."""

from datetime import datetime, timezone
import json
import logging
from urllib.parse import urlparse
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.schemas import DeepAnalysis, PaperCard, PaperSummary

logger = logging.getLogger("paperspec.db")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS papers (
    paper_id TEXT PRIMARY KEY,
    openalex_id TEXT,
    canonical_url TEXT NOT NULL,
    source_url TEXT NOT NULL,
    metadata JSONB NOT NULL,
    impact_metrics JSONB NOT NULL,
    lineage JSONB NOT NULL,
    ai_analysis JSONB,
    deep_analysis JSONB,
    analysis_status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE papers ADD COLUMN IF NOT EXISTS deep_analysis JSONB;

CREATE INDEX IF NOT EXISTS papers_updated_at_idx ON papers (updated_at DESC);
CREATE INDEX IF NOT EXISTS papers_openalex_id_idx ON papers (openalex_id);

CREATE TABLE IF NOT EXISTS paper_aliases (
    normalized_url TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(paper_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def _normalize_pg_conninfo(database_url: str) -> str:
    """Normalize postgres:// scheme and ensure SSL for non-local cloud hosts if omitted."""
    url = database_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    is_local = (
        not host
        or host.startswith("/")
        or host in {"localhost", "127.0.0.1", "::1", "db", "postgres"}
    )
    if not is_local and "sslmode=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}sslmode=require"
    return url


class PaperRepository:
    """Repository backed by PostgreSQL (psycopg_pool) or bounded in-memory dict if DATABASE_URL is empty."""

    MAX_MEM_PAPERS = 200

    def __init__(self, database_url: str = "") -> None:
        self.database_url = database_url
        self.db_error: str | None = None
        self._pool: AsyncConnectionPool | None = None
        self._mem_papers: dict[str, PaperCard] = {}
        self._mem_aliases: dict[str, str] = {}

    @property
    def using_postgres(self) -> bool:
        return self._pool is not None

    async def init(self) -> None:
        """Open connection pool and ensure tables exist; fall back to memory if DB is unreachable."""
        if not self.database_url:
            return
        conninfo = _normalize_pg_conninfo(self.database_url)
        pool = AsyncConnectionPool(
            conninfo=conninfo,
            min_size=1,
            max_size=10,
            timeout=5.0,
            kwargs={"row_factory": dict_row, "connect_timeout": 4},
            open=False,
        )
        try:
            await pool.open(wait=True, timeout=5.0)
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(SCHEMA_SQL)
                await conn.commit()
            self._pool = pool
            self.db_error = None
        except Exception as exc:
            self.db_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "PostgreSQL unavailable (%s). Falling back to in-memory storage.",
                self.db_error,
            )
            try:
                await pool.close()
            except Exception:
                pass
            self._pool = None

    async def close(self) -> None:
        """Close PostgreSQL pool gracefully."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _row_to_card(self, row: dict, *, cached: bool) -> PaperCard:
        return PaperCard(
            paper_id=row["paper_id"],
            canonical_url=row["canonical_url"],
            source_url=row["source_url"],
            metadata=row["metadata"],
            impact_metrics=row["impact_metrics"],
            lineage=row["lineage"],
            ai_analysis=row["ai_analysis"],
            deep_analysis=row.get("deep_analysis"),
            analysis_status=row["analysis_status"],
            cached=cached,
            updated_at=row["updated_at"],
        )

    async def get_by_id(self, paper_id: str) -> PaperCard | None:
        """Fetch cached PaperCard by canonical paper_id."""
        if self._pool is None:
            card = self._mem_papers.get(paper_id)
            return card.model_copy(update={"cached": True}) if card else None

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT paper_id, canonical_url, source_url, metadata,
                           impact_metrics, lineage, ai_analysis, deep_analysis,
                           analysis_status, updated_at
                    FROM papers
                    WHERE paper_id = %s
                    """,
                    (paper_id,),
                )
                row = await cur.fetchone()
                return self._row_to_card(row, cached=True) if row else None

    async def get_by_alias(self, normalized_url: str) -> PaperCard | None:
        """Fetch cached PaperCard by normalized source URL alias."""
        if self._pool is None:
            pid = self._mem_aliases.get(normalized_url)
            if not pid:
                return None
            return await self.get_by_id(pid)

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT p.paper_id, p.canonical_url, p.source_url, p.metadata,
                           p.impact_metrics, p.lineage, p.ai_analysis, p.deep_analysis,
                           p.analysis_status, p.updated_at
                    FROM paper_aliases a
                    JOIN papers p ON p.paper_id = a.paper_id
                    WHERE a.normalized_url = %s
                    """,
                    (normalized_url,),
                )
                row = await cur.fetchone()
                return self._row_to_card(row, cached=True) if row else None

    async def get_many_by_ids(self, paper_ids: list[str]) -> list[PaperCard]:
        """Fetch multiple cached PaperCards preserving requested ID order."""
        cards: list[PaperCard] = []
        for pid in paper_ids:
            card = await self.get_by_id(pid)
            if card:
                cards.append(card)
        return cards

    async def save_card(self, card: PaperCard, *, alias_urls: list[str]) -> PaperCard:
        """Upsert PaperCard and any URL aliases atomically."""
        now = datetime.now(timezone.utc)
        saved = card.model_copy(update={"updated_at": now, "cached": False})

        if self._pool is None:
            existing = self._mem_papers.get(saved.paper_id)
            if existing and saved.deep_analysis is None:
                saved = saved.model_copy(update={"deep_analysis": existing.deep_analysis})
            self._mem_papers[saved.paper_id] = saved
            for alias in alias_urls:
                self._mem_aliases[alias] = saved.paper_id
            if len(self._mem_papers) > self.MAX_MEM_PAPERS:
                oldest = sorted(
                    self._mem_papers.items(), key=lambda kv: kv[1].updated_at
                )[: len(self._mem_papers) - self.MAX_MEM_PAPERS]
                evicted_ids = {pid for pid, _ in oldest}
                for pid in evicted_ids:
                    self._mem_papers.pop(pid, None)
                self._mem_aliases = {
                    k: v for k, v in self._mem_aliases.items() if v not in evicted_ids
                }
            return saved

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    INSERT INTO papers (
                        paper_id, openalex_id, canonical_url, source_url,
                        metadata, impact_metrics, lineage, ai_analysis, deep_analysis,
                        analysis_status, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s)
                    ON CONFLICT (paper_id) DO UPDATE SET
                        openalex_id = EXCLUDED.openalex_id,
                        canonical_url = EXCLUDED.canonical_url,
                        source_url = EXCLUDED.source_url,
                        metadata = EXCLUDED.metadata,
                        impact_metrics = EXCLUDED.impact_metrics,
                        lineage = EXCLUDED.lineage,
                        ai_analysis = COALESCE(EXCLUDED.ai_analysis, papers.ai_analysis),
                        deep_analysis = COALESCE(EXCLUDED.deep_analysis, papers.deep_analysis),
                        analysis_status = EXCLUDED.analysis_status,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        saved.paper_id,
                        saved.metadata.openalex_id,
                        saved.canonical_url,
                        saved.source_url,
                        json.dumps(saved.metadata.model_dump(mode="json")),
                        json.dumps(saved.impact_metrics.model_dump(mode="json")),
                        json.dumps(saved.lineage.model_dump(mode="json")),
                        json.dumps(saved.ai_analysis.model_dump(mode="json"))
                        if saved.ai_analysis
                        else None,
                        json.dumps(saved.deep_analysis.model_dump(mode="json"))
                        if saved.deep_analysis
                        else None,
                        saved.analysis_status,
                        now,
                        now,
                    ),
                )
                for alias in set(alias_urls):
                    await cur.execute(
                        """
                        INSERT INTO paper_aliases (normalized_url, paper_id)
                        VALUES (%s, %s)
                        ON CONFLICT (normalized_url) DO UPDATE SET
                            paper_id = EXCLUDED.paper_id
                        """,
                        (alias, saved.paper_id),
                    )
            await conn.commit()

        return saved

    async def update_deep_analysis(
        self, paper_id: str, deep_analysis: DeepAnalysis
    ) -> PaperCard | None:
        """Persist full-text DeepAnalysis on an existing cached PaperCard."""
        now = datetime.now(timezone.utc)
        if self._pool is None:
            card = self._mem_papers.get(paper_id)
            if not card:
                return None
            updated = card.model_copy(
                update={"deep_analysis": deep_analysis, "updated_at": now, "cached": False}
            )
            self._mem_papers[paper_id] = updated
            return updated

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    UPDATE papers
                    SET deep_analysis = %s::jsonb, updated_at = %s
                    WHERE paper_id = %s
                    RETURNING paper_id, canonical_url, source_url, metadata,
                              impact_metrics, lineage, ai_analysis, deep_analysis,
                              analysis_status, updated_at
                    """,
                    (
                        json.dumps(deep_analysis.model_dump(mode="json")),
                        now,
                        paper_id,
                    ),
                )
                row = await cur.fetchone()
            await conn.commit()
            return self._row_to_card(row, cached=False) if row else None

    async def list_recent(self, limit: int = 25) -> list[PaperSummary]:
        """Return recent resolved papers ordered by latest update."""
        if self._pool is None:
            cards = sorted(
                self._mem_papers.values(), key=lambda c: c.updated_at, reverse=True
            )[:limit]
            return [
                PaperSummary(
                    paper_id=c.paper_id,
                    title=c.metadata.title,
                    venue=c.metadata.venue,
                    year=c.metadata.year,
                    citation_count=c.impact_metrics.citation_count,
                    impact_tier=c.impact_metrics.impact_tier,
                    superseded_signal=c.lineage.superseded_signal,
                    has_deep_analysis=c.deep_analysis is not None,
                    updated_at=c.updated_at,
                )
                for c in cards
            ]

        async with self._pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT paper_id, metadata, impact_metrics, lineage,
                           (deep_analysis IS NOT NULL) AS has_deep_analysis,
                           updated_at
                    FROM papers
                    ORDER BY updated_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                rows = await cur.fetchall()
                return [
                    PaperSummary(
                        paper_id=r["paper_id"],
                        title=r["metadata"]["title"],
                        venue=r["metadata"].get("venue"),
                        year=r["metadata"].get("year"),
                        citation_count=r["impact_metrics"].get("citation_count", 0),
                        impact_tier=r["impact_metrics"].get("impact_tier", "Emerging"),
                        superseded_signal=r["lineage"].get("superseded_signal", "none"),
                        has_deep_analysis=bool(r.get("has_deep_analysis")),
                        updated_at=r["updated_at"],
                    )
                    for r in rows
                ]
