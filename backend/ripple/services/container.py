"""Wiring of repositories, configuration and services (manual dependency injection)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import Engine

from ripple.config import AnalysisConfig, default_analysis_config
from ripple.persistence.db import Clock, init_db, make_engine, utc_now
from ripple.persistence.graph_store import GraphStore
from ripple.persistence.repositories import (
    AssessmentRepository,
    AuditRepository,
    DocumentRepository,
    JobRepository,
    LLMCacheRepository,
    MetricsRepository,
    ReviewRepository,
    SimulationRepository,
    UserRepository,
)
from ripple.services.blobs import BlobStore
from ripple.settings import Settings
from ripple.telemetry.recorder import Recorder

if TYPE_CHECKING:  # pragma: no cover
    from ripple.ai.service import AIService  # type: ignore[import-untyped,unused-ignore]


@dataclass
class Services:
    settings: Settings
    engine: Engine
    graph: GraphStore
    docs: DocumentRepository
    reviews: ReviewRepository
    jobs: JobRepository
    assessments: AssessmentRepository
    simulations: SimulationRepository
    audit: AuditRepository
    users: UserRepository
    metrics: MetricsRepository
    llm_cache: LLMCacheRepository
    blobs: BlobStore
    recorder: Recorder
    analysis: AnalysisConfig
    clock: Clock
    ai: AIService | None = None  # set when the AI layer is wired in
    extras: dict[str, Any] = field(default_factory=dict)


def build_services(
    settings: Settings,
    *,
    clock: Clock = utc_now,
    analysis: AnalysisConfig | None = None,
    start_recorder: bool = True,
) -> Services:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.resolved_db_path())
    init_db(engine)
    metrics = MetricsRepository(engine, clock)
    recorder = Recorder(metrics)
    if start_recorder:
        recorder.start()
    svc = Services(
        settings=settings,
        engine=engine,
        graph=GraphStore(engine, clock),
        docs=DocumentRepository(engine, clock),
        reviews=ReviewRepository(engine, clock),
        jobs=JobRepository(engine, clock),
        assessments=AssessmentRepository(engine, clock),
        simulations=SimulationRepository(engine, clock),
        audit=AuditRepository(engine, clock),
        users=UserRepository(engine, clock),
        metrics=metrics,
        llm_cache=LLMCacheRepository(engine, clock),
        blobs=BlobStore(settings.blob_dir),
        recorder=recorder,
        analysis=analysis or default_analysis_config(),
        clock=clock,
    )
    return svc
