"""HTTP API. Every route checks its permission on the server; the UI only mirrors it."""

import json
import statistics
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ripple import __version__
from ripple.ai.service import AIService
from ripple.config import REPO_ROOT
from ripple.domain.canonical import to_plain
from ripple.domain.model import (
    Criticality,
    EntityType,
    Redundancy,
    RelationType,
    to_micro,
)
from ripple.domain.rules import RuleError
from ripple.graph.impact import ENGINE_VERSION, AnalysisError
from ripple.graph.structure import find_cycles, graph_diff, neighbourhood, shortest_path
from ripple.ingestion.files import UploadRejected
from ripple.persistence.graph_store import (
    ChangeSet,
    DeleteEntity,
    DeleteRelationship,
    PutEntity,
    PutRelationship,
    StoreError,
    relationship_id,
)
from ripple.services.assessments import AssessmentRequest, AssessmentService, ClarificationNeeded
from ripple.services.auth import AuthService, Permission, require
from ripple.services.container import Services, build_services
from ripple.services.governance import obligation_conflicts
from ripple.services.ingestion import IngestionService
from ripple.services.reviews import ReviewService
from ripple.services.seed import ensure_demo_users, seed_demo
from ripple.settings import Settings
from ripple.simulation.engine import op_from_json, simulate
from ripple.simulation.strategies import Phase, ReplacementSpec, Strategy, default_strategies
from ripple.telemetry.recorder import peak_rss_mb

COOKIE = "ripple_session"


class App:
    """Process-wide application state, created once at startup."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.svc: Services = build_services(settings)
        self.ai = AIService(self.svc)
        self.svc.ai = self.ai
        use_ai_extraction = settings.ai_enabled
        self.ingestion = IngestionService(self.svc, self.ai if use_ai_extraction else None)
        self.assessments = AssessmentService(self.svc, self.ai)
        self.reviews = ReviewService(self.svc)
        self.auth = AuthService(self.svc)
        self.started = time.time()
        self.seed_status: dict[str, Any] = {"state": "idle"}

    def startup(self) -> None:
        interrupted = self.svc.jobs.mark_interrupted()
        if interrupted:
            self.svc.audit.record(
                "system", "ingestion.interrupted", "job", ",".join(map(str, interrupted)), {}
            )
        ensure_demo_users(self.svc)
        if self.settings.seed_demo and self.svc.graph.current_version() == 0:
            self.seed_status = {"state": "seeding"}
            # deterministic seeding: the demo graph should not depend on model availability
            seeder = IngestionService(self.svc, None)
            self.seed_status = {"state": "done", **seed_demo(self.svc, seeder)}

    def shutdown(self) -> None:
        self.svc.recorder.stop()
        self.ingestion.shutdown()


def create_app(settings: Settings | None = None) -> FastAPI:
    st = settings or Settings()
    state: dict[str, App] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        app_state = App(st)
        state["app"] = app_state
        app_state.startup()
        yield
        app_state.shutdown()

    api = FastAPI(
        title="Ripple AI",
        version=__version__,
        lifespan=lifespan,
        description="Organisational change impact intelligence. All analysis is deterministic; "
        "AI output is labelled and validated.",
    )
    api.add_middleware(
        CORSMiddleware,
        allow_origins=list(st.cors_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def A() -> App:
        return state["app"]

    @api.middleware("http")
    async def timing(request: Request, call_next: Callable[..., Any]) -> Response:
        t0 = time.perf_counter()
        response: Response = await call_next(request)
        if request.url.path.startswith("/api/"):
            route = request.scope.get("route")
            path = getattr(route, "path", request.url.path)
            ms = (time.perf_counter() - t0) * 1000
            response.headers["Server-Timing"] = f"app;dur={ms:.1f}"
            if "app" in state:
                state["app"].svc.recorder.record(
                    "api_request",
                    f"{request.method} {path}",
                    duration_ms=ms,
                    value=response.status_code,
                )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @api.exception_handler(StoreError)
    async def store_error(_: Request, exc: StoreError) -> JSONResponse:
        body: dict[str, Any] = {"error": type(exc).__name__, "detail": str(exc)}
        if isinstance(exc, ClarificationNeeded):
            body["routed"] = to_plain(exc.routed.__dict__)
            body["trace"] = exc.trace
        return JSONResponse(status_code=getattr(exc, "status_code", 400), content=body)

    @api.exception_handler(UploadRejected)
    async def upload_error(_: Request, exc: UploadRejected) -> JSONResponse:
        return JSONResponse(
            status_code=422, content={"error": "UploadRejected", "detail": str(exc)}
        )

    @api.exception_handler(AnalysisError)
    async def analysis_error(_: Request, exc: AnalysisError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"error": "AnalysisError", "detail": str(exc)})

    @api.exception_handler(RuleError)
    async def rule_error(_: Request, exc: RuleError) -> JSONResponse:
        return JSONResponse(
            status_code=500, content={"error": "ConfigurationError", "detail": str(exc)}
        )

    # ------------------------------------------------------------------ auth
    def current_user(request: Request) -> dict[str, Any]:
        token = request.cookies.get(COOKIE)
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        return A().auth.authenticate(token)

    User = Annotated[dict[str, Any], Depends(current_user)]

    def perm(p: Permission) -> Callable[[dict[str, Any]], dict[str, Any]]:
        def dep(user: User) -> dict[str, Any]:
            require(user, p)
            return user

        return dep

    Reader = Annotated[dict[str, Any], Depends(perm(Permission.READ))]
    Editor = Annotated[dict[str, Any], Depends(perm(Permission.GRAPH_WRITE))]
    Uploader = Annotated[dict[str, Any], Depends(perm(Permission.DOCS_UPLOAD))]
    Curator = Annotated[dict[str, Any], Depends(perm(Permission.CURATE))]
    Assessor = Annotated[dict[str, Any], Depends(perm(Permission.ASSESS))]
    Simulator = Annotated[dict[str, Any], Depends(perm(Permission.SIMULATE))]
    Auditor = Annotated[dict[str, Any], Depends(perm(Permission.AUDIT))]
    Admin = Annotated[dict[str, Any], Depends(perm(Permission.ADMIN))]

    class LoginBody(BaseModel):
        username: str = Field(max_length=64)
        password: str = Field(max_length=256)

    @api.post("/api/auth/login")
    def login(body: LoginBody, response: Response) -> dict[str, Any]:
        token, user = A().auth.login(body.username, body.password)
        response.set_cookie(
            COOKIE,
            token,
            httponly=True,
            samesite="strict",
            max_age=A().settings.session_hours * 3600,
            path="/",
        )
        return {"user": user, "token": token}

    @api.post("/api/auth/logout")
    def logout(request: Request, response: Response) -> dict[str, str]:
        token = request.cookies.get(COOKIE)
        if token:
            A().auth.logout(token)
        response.delete_cookie(COOKIE, path="/")
        return {"status": "signed out"}

    @api.get("/api/auth/me")
    def me(user: User) -> dict[str, Any]:
        return user

    # ---------------------------------------------------------------- system
    @api.get("/api/health")
    def health() -> dict[str, Any]:
        a = A()
        return {
            "status": "ok",
            "version": __version__,
            "engine_version": ENGINE_VERSION,
            "graph_version": a.svc.graph.current_version(),
            "seed": a.seed_status,
        }

    @api.get("/api/system/status")
    def system_status(_: Reader) -> dict[str, Any]:
        a = A()
        return {
            "version": __version__,
            "engine_version": ENGINE_VERSION,
            "graph_version": a.svc.graph.current_version(),
            "ai": a.ai.status(),
            "config": a.svc.analysis.snapshot(),
            "uptime_s": round(time.time() - a.started),
            "peak_rss_mb": round(peak_rss_mb(), 1),
        }

    @api.get("/api/dashboard")
    def dashboard(_: Reader) -> dict[str, Any]:
        a = A()
        return {
            **a.assessments.dashboard(),
            "ai": a.ai.status(),
            "documents": a.svc.docs.stats(),
            "versions": a.svc.graph.versions(limit=8),
        }

    # ----------------------------------------------------------------- graph
    def _entity_json(view: Any, n: str) -> dict[str, Any]:
        e = view.node(n)
        return {
            "id": e.id,
            "name": e.name,
            "type": e.type.value,
            "criticality": e.criticality.value if e.criticality else None,
            "redundancy": e.redundancy.value,
            "attributes": dict(e.attributes),
            "class": e.cls.value,
        }

    def _edge_json(e: Any) -> dict[str, Any]:
        return {
            "id": e.id,
            "source": e.source,
            "target": e.target,
            "type": e.type.value,
            "strength": None if e.strength is None else e.strength / 1_000_000,
            "criticality": e.criticality.value if e.criticality else None,
            "status": e.status.value,
            "evidence_count": e.evidence_count,
        }

    @api.get("/api/graph")
    def get_graph(_: Reader, version: int | None = None) -> dict[str, Any]:
        v = A().svc.graph.load(version)
        return {
            "version": v.version,
            "nodes": [_entity_json(v, n) for n in v.node_ids()],
            "edges": [_edge_json(e) for e in v.edges()],
        }

    @api.get("/api/graph/versions")
    def graph_versions(_: Reader, limit: int = Query(100, le=500)) -> list[dict[str, Any]]:
        return A().svc.graph.versions(limit)

    @api.get("/api/graph/diff")
    def diff(
        _: Reader, from_version: int = Query(alias="from"), to_version: int = Query(alias="to")
    ) -> dict[str, Any]:
        g = A().svc.graph
        out: dict[str, Any] = to_plain(graph_diff(g.load(from_version), g.load(to_version)))
        return out

    @api.get("/api/graph/analysis")
    def graph_analysis(_: Reader) -> dict[str, Any]:
        a = A()
        v = a.svc.graph.load()
        spof, cached = a.assessments.spof_report(v)
        return {
            "version": v.version,
            "spofs": to_plain(spof),
            "spof_cached": cached,
            "cycles": [to_plain(c) for c in find_cycles(v)],
            "policy_conflicts": obligation_conflicts(a.svc, v),
        }

    @api.get("/api/graph/neighbourhood/{entity_id}")
    def graph_neighbourhood(
        entity_id: str, _: Reader, direction: str = "both", hops: int = Query(2, ge=1, le=6)
    ) -> dict[str, Any]:
        v = A().svc.graph.load()
        if not v.has_node(entity_id):
            raise HTTPException(404, f"entity {entity_id} not found")
        if direction not in ("both", "upstream", "downstream"):
            raise HTTPException(422, "direction must be both, upstream or downstream")
        nodes, edges, truncated = neighbourhood(v, entity_id, direction=direction, max_hops=hops)
        return {
            "center": entity_id,
            "direction": direction,
            "hops": hops,
            "truncated": truncated,
            "nodes": [_entity_json(v, n) for n in nodes],
            "edges": [_edge_json(v.edge(e)) for e in edges],
        }

    @api.get("/api/graph/path")
    def graph_path(_: Reader, source: str, target: str, undirected: bool = False) -> dict[str, Any]:
        v = A().svc.graph.load()
        p = shortest_path(v, source, target, undirected=undirected)
        return {"path": list(p) if p else None}

    @api.get("/api/entities")
    def list_entities(
        _: Reader, q: str = "", type: str | None = None, limit: int = Query(200, le=1000)
    ) -> list[dict[str, Any]]:
        v = A().svc.graph.load()
        ql = q.lower().strip()
        out = []
        for n in v.node_ids():
            e = v.node(n)
            if type and e.type.value != type:
                continue
            if ql and ql not in e.name.lower() and ql not in n:
                continue
            out.append({**_entity_json(v, n), "degree": len(v.in_edges(n)) + len(v.out_edges(n))})
            if len(out) >= limit:
                break
        return out

    @api.get("/api/entities/{entity_id}")
    def get_entity(entity_id: str, _: Reader) -> dict[str, Any]:
        a = A()
        v = a.svc.graph.load()
        resolved = a.svc.graph.resolve(entity_id)
        if not v.has_node(resolved):
            raise HTTPException(404, f"entity {entity_id} not found")
        row = a.svc.graph.entity_row(resolved)
        spof, _c = a.assessments.spof_report(v)
        return {
            **_entity_json(v, resolved),
            "row_version": row["row_version"],
            "aliases": row["aliases"],
            "description": row["description"],
            "redirected_from": entity_id if resolved != entity_id else None,
            "outgoing": [_edge_json(e) for e in v.out_edges(resolved)],
            "incoming": [_edge_json(e) for e in v.in_edges(resolved)],
            "evidence": a.svc.graph.evidence_for(entity_id=resolved),
            "history": a.svc.graph.entity_history(resolved),
            "spof": next((to_plain(s) for s in spof.entities if s.id == resolved), None),
        }

    class EntityBody(BaseModel):
        name: str = Field(min_length=1, max_length=200)
        type: EntityType
        criticality: Criticality | None = None
        redundancy: Redundancy | None = None
        description: str | None = Field(default=None, max_length=4000)
        aliases: list[str] = Field(default_factory=list, max_length=20)
        attributes: dict[str, Any] = Field(default_factory=dict)
        expected_row_version: int | None = None
        base_version: int | None = None

    def _commit(user: dict[str, Any], reason: str, *ops: Any, base: int | None = None) -> int:
        g = A().svc.graph
        res = g.commit(
            ChangeSet(
                base if base is not None else g.current_version(),
                user["username"],
                "manual_edit",
                reason,
                tuple(ops),
            )
        )
        A().svc.audit.record(
            user["username"],
            "graph.edit",
            "graph",
            str(res.version),
            {"reason": reason, "noop": res.noop, "summary": res.summary},
        )
        return res.version

    @api.post("/api/entities", status_code=201)
    def create_entity(body: EntityBody, user: Editor) -> dict[str, Any]:
        op = PutEntity(
            None,
            body.name.strip(),
            body.type,
            body.criticality,
            body.redundancy,
            body.description,
            tuple(body.aliases),
            dict(body.attributes),
        )
        g = A().svc.graph
        res = g.commit(
            ChangeSet(
                body.base_version or g.current_version(),
                user["username"],
                "manual_edit",
                f"create {body.name}",
                (op,),
            )
        )
        A().svc.audit.record(
            user["username"],
            "entity.created",
            "entity",
            ",".join(res.created_entities.values()),
            {},
        )
        return {"graph_version": res.version, "id": next(iter(res.created_entities.values()), None)}

    @api.put("/api/entities/{entity_id}")
    def update_entity(entity_id: str, body: EntityBody, user: Editor) -> dict[str, Any]:
        op = PutEntity(
            entity_id,
            body.name.strip(),
            body.type,
            body.criticality,
            body.redundancy,
            body.description,
            tuple(body.aliases),
            dict(body.attributes),
            expected_row_version=body.expected_row_version,
        )
        return {"graph_version": _commit(user, f"edit {entity_id}", op, base=body.base_version)}

    @api.delete("/api/entities/{entity_id}")
    def delete_entity(
        entity_id: str, user: Editor, expected_row_version: int | None = None
    ) -> dict[str, Any]:
        return {
            "graph_version": _commit(
                user, f"delete {entity_id}", DeleteEntity(entity_id, expected_row_version)
            )
        }

    @api.get("/api/relationships/{rel_id}")
    def get_relationship(rel_id: str, _: Reader) -> dict[str, Any]:
        a = A()
        row = a.svc.graph.relationship_row(rel_id)
        ev = a.svc.graph.evidence_for(relationship_id=rel_id, include_closed=True)
        for e in ev:
            if e.get("passage_id"):
                p = a.svc.docs.passage(e["passage_id"])
                e["passage"] = p and {
                    "text": p["text"],
                    "document_id": p["document_id"],
                    "title": p["title"],
                    "is_current": p["current_version_id"] == p["document_version_id"],
                }
        return {
            **{k: v for k, v in row.items() if k not in ("row_id",)},
            "strength": None if row["strength"] is None else row["strength"] / 1_000_000,
            "evidence": ev,
            "history": a.svc.graph.relationship_history(rel_id),
        }

    class RelBody(BaseModel):
        source: str
        target: str
        type: RelationType
        strength: float | None = Field(default=None, ge=0, le=1)
        criticality: Criticality | None = None
        description: str | None = Field(default=None, max_length=4000)
        expected_row_version: int | None = None

    @api.post("/api/relationships", status_code=201)
    def create_relationship(body: RelBody, user: Editor) -> dict[str, Any]:
        op = PutRelationship(
            body.source,
            body.target,
            body.type,
            None if body.strength is None else to_micro(body.strength),
            body.criticality,
            manually_confirmed=True,
            description=body.description,
        )
        v = _commit(user, f"add {body.source} {body.type.value} {body.target}", op)
        return {"graph_version": v, "id": relationship_id(body.source, body.target, body.type)}

    @api.put("/api/relationships/{rel_id}")
    def update_relationship(rel_id: str, body: RelBody, user: Editor) -> dict[str, Any]:
        if relationship_id(body.source, body.target, body.type) != rel_id:
            raise HTTPException(
                422, "source, target and type identify a relationship and cannot change"
            )
        op = PutRelationship(
            body.source,
            body.target,
            body.type,
            None if body.strength is None else to_micro(body.strength),
            body.criticality,
            manually_confirmed=True,
            description=body.description,
            expected_row_version=body.expected_row_version,
            merge=True,
            clear_strength=body.strength is None,
        )
        return {"graph_version": _commit(user, f"edit {rel_id}", op)}

    @api.delete("/api/relationships/{rel_id}")
    def delete_relationship(
        rel_id: str, user: Editor, expected_row_version: int | None = None
    ) -> dict[str, Any]:
        return {
            "graph_version": _commit(
                user, f"delete {rel_id}", DeleteRelationship(rel_id, expected_row_version)
            )
        }

    # ------------------------------------------------------------- documents
    @api.get("/api/documents")
    def documents(_: Reader) -> list[dict[str, Any]]:
        return A().svc.docs.list_documents()

    @api.post("/api/documents", status_code=202)
    async def upload(
        user: Uploader, file: UploadFile = File(...), wait: bool = Form(False)
    ) -> dict[str, Any]:
        limit = A().settings.max_upload_bytes
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise UploadRejected(f"file exceeds the {limit:,} byte limit")
        import asyncio

        out = await asyncio.to_thread(
            A().ingestion.submit, file.filename or "upload", data, user["username"], wait=wait
        )
        result: dict[str, Any] = to_plain(out)
        return result

    @api.get("/api/documents/{doc_id}")
    def document(doc_id: str, _: Reader) -> dict[str, Any]:
        a = A()
        docs = {d["id"]: d for d in a.svc.docs.list_documents()}
        if doc_id not in docs:
            raise HTTPException(404, "document not found")
        d = docs[doc_id]
        versions = a.svc.docs.versions_of(doc_id)
        cur = d.get("current_version_id")
        passages = a.svc.docs.passages_for_version(cur) if cur else []
        ev_rows = []
        if cur:
            from sqlalchemy import text

            with a.svc.engine.connect() as conn:
                ev_rows = [
                    dict(r)
                    for r in conn.execute(
                        text(
                            "SELECT e.relationship_id, e.entity_id, e.passage_id, e.method, e.polarity, e.quote, "
                            "e.valid_to FROM evidence e WHERE e.document_version_id = :v ORDER BY e.id"
                        ),
                        {"v": cur},
                    ).mappings()
                ]
        return {
            **d,
            "versions": versions,
            "passages": passages,
            "evidence": ev_rows,
            "reviews": [
                r
                for r in a.svc.reviews.list_all(status=None, limit=1000)
                if r.get("document_version_id") in {v["id"] for v in versions}
            ],
        }

    @api.get("/api/passages/{passage_id}")
    def passage(passage_id: str, _: Reader) -> dict[str, Any]:
        p = A().svc.docs.passage(passage_id)
        if p is None:
            raise HTTPException(404, "passage not found")
        return p

    @api.get("/api/search")
    def search(
        _: Reader, q: str = Query(min_length=2, max_length=200), limit: int = Query(20, le=50)
    ) -> list[dict[str, Any]]:
        return A().svc.docs.search(q, limit=limit)

    @api.get("/api/jobs")
    def jobs(_: Reader) -> list[dict[str, Any]]:
        return A().svc.jobs.list_all(limit=200)

    @api.get("/api/jobs/{job_id}")
    def job(job_id: int, _: Reader) -> dict[str, Any]:
        return A().svc.jobs.get(job_id)

    @api.post("/api/jobs/{job_id}/rerun", status_code=202)
    def rerun(job_id: int, user: Uploader) -> dict[str, Any]:
        return {"job_id": A().ingestion.rerun(job_id, user["username"])}

    # --------------------------------------------------------------- reviews
    @api.get("/api/reviews")
    def reviews(
        _: Reader, status: str | None = "open", kind: str | None = None
    ) -> list[dict[str, Any]]:
        return A().svc.reviews.list_all(status=status or None, kind=kind, limit=500)

    class DecisionBody(BaseModel):
        action: str
        params: dict[str, Any] = Field(default_factory=dict)

    @api.post("/api/reviews/{item_id}/decision")
    def decide(item_id: int, body: DecisionBody, user: Curator) -> dict[str, Any]:
        return A().reviews.decide(item_id, body.action, user["username"], body.params)

    # ----------------------------------------------------------- assessments
    class AssessBody(BaseModel):
        title: str = Field(default="", max_length=200)
        description: str = Field(default="", max_length=4000)
        text: str = Field(default="", max_length=4000)
        kind: str | None = None
        targets: list[str] = Field(default_factory=list, max_length=10)
        replacement_id: str | None = None
        replacement_name: str | None = Field(default=None, max_length=120)
        replacement_type: str = "system"
        compatibility: float = Field(default=0.0, ge=0, le=1)
        parity: float = Field(default=0.7, ge=0, le=1)
        max_depth: int | None = Field(default=None, ge=1, le=12)
        min_impact: float | None = Field(default=None, ge=0.001, le=1)
        ai_mode: str = Field(default="auto", pattern="^(auto|off|full)$")
        constraints: dict[str, Any] = Field(default_factory=dict)

    @api.post("/api/assessments", status_code=201)
    def create_assessment(body: AssessBody, user: Assessor) -> dict[str, Any]:
        return A().assessments.create(AssessmentRequest(**body.model_dump()), user)

    class AskBody(BaseModel):
        text: str = Field(min_length=3, max_length=2000)
        ai_mode: str = Field(default="auto", pattern="^(auto|off|full)$")

    @api.post("/api/ask")
    def ask(body: AskBody, user: Assessor) -> dict[str, Any]:
        return A().assessments.ask(body.text, user, body.ai_mode)

    @api.post("/api/assessments/interpret")
    def interpret(body: AskBody, _: Assessor) -> dict[str, Any]:
        from ripple.planner.router import route

        v = A().svc.graph.load()
        r = route(body.text, v)
        return {
            **to_plain(r.__dict__),
            "complete": r.complete,
            "targets_named": [
                {"id": t, "name": v.node(t).name, "type": v.node(t).type.value} for t in r.targets
            ],
        }

    @api.get("/api/assessments")
    def assessments(_: Reader) -> list[dict[str, Any]]:
        return A().svc.assessments.list_all(limit=200)

    @api.get("/api/assessments/{aid}")
    def assessment(aid: int, _: Reader) -> dict[str, Any]:
        return A().assessments.get(aid)

    class ReviewBody(BaseModel):
        decision: str = Field(pattern="^(approve|reject|comment)$")
        comment: str = Field(default="", max_length=4000)
        expected_row_version: int | None = None

    @api.post("/api/assessments/{aid}/review")
    def review_assessment(aid: int, body: ReviewBody, user: User) -> dict[str, Any]:
        require(user, Permission.APPROVE if body.decision != "comment" else Permission.READ)
        return A().assessments.review(
            aid, user, body.decision, body.comment, body.expected_row_version
        )

    @api.post("/api/assessments/{aid}/reproduce")
    def reproduce(aid: int, user: Reader) -> dict[str, Any]:
        return A().assessments.reproduce(aid, user)

    # ----------------------------------------------------------- simulations
    class SimBody(BaseModel):
        title: str = Field(default="", max_length=200)
        target: str
        replacement_id: str | None = None
        replacement_name: str | None = Field(default=None, max_length=120)
        replacement_type: str = "system"
        compatibility: float = Field(default=0.0, ge=0, le=1)
        parity: float = Field(default=0.7, ge=0, le=1)
        validated_parity: float = Field(default=0.95, ge=0, le=1)
        adapter_compatibility: float = Field(default=0.9, ge=0, le=1)
        strategies: list[str] = Field(
            default_factory=lambda: ["immediate", "phased", "parallel", "compat_layer"]
        )
        custom: list[dict[str, Any]] = Field(default_factory=list, max_length=4)
        expected_row_version: int | None = None

    def _sim_run(body: SimBody) -> tuple[dict[str, Any], int, dict[str, Any]]:
        a = A()
        view = a.svc.graph.load()
        if not view.has_node(body.target):
            raise HTTPException(404, f"entity {body.target} not found")
        from ripple.domain.model import EntityRecord
        from ripple.persistence.graph_store import slugify

        old = view.node(body.target)
        if body.replacement_id:
            if not view.has_node(body.replacement_id):
                raise HTTPException(404, "replacement entity not found")
            spec = ReplacementSpec(
                body.target,
                existing_replacement=body.replacement_id,
                compatibility=to_micro(body.compatibility),
                parity=to_micro(body.parity),
                validated_parity=to_micro(body.validated_parity),
                adapter_compatibility=to_micro(body.adapter_compatibility),
            )
        else:
            name = (body.replacement_name or f"New {old.name}").strip()
            rid = slugify(name)
            while view.has_node(rid):
                rid += "-new"
            spec = ReplacementSpec(
                body.target,
                EntityRecord(
                    rid,
                    name,
                    EntityType(body.replacement_type),
                    old.criticality,
                    Redundancy.UNKNOWN,
                    {"proposed": True},
                ),
                compatibility=to_micro(body.compatibility),
                parity=to_micro(body.parity),
                validated_parity=to_micro(body.validated_parity),
                adapter_compatibility=to_micro(body.adapter_compatibility),
            )
        strategies = [
            s
            for s in default_strategies(view, spec, a.svc.analysis.rules)
            if s.key in body.strategies
        ]
        for i, c in enumerate(body.custom):
            try:
                phases = tuple(
                    Phase(
                        p.get("name") or f"Phase {j + 1}",
                        p.get("description", ""),
                        tuple(op_from_json(o) for o in p.get("ops", [])),
                    )
                    for j, p in enumerate(c.get("phases", []))
                )
            except (KeyError, ValueError, TypeError) as exc:
                raise HTTPException(422, f"custom scenario {i + 1}: {exc}") from exc
            strategies.append(
                Strategy(
                    f"custom_{i + 1}",
                    c.get("name") or f"Custom scenario {i + 1}",
                    c.get("description", "User-defined scenario"),
                    {"custom": True},
                    phases,
                )
            )
        if not strategies:
            raise HTTPException(422, "choose at least one strategy")
        spof, _ = a.assessments.spof_report(view)
        t0 = time.perf_counter()
        try:
            res = simulate(view, strategies, a.svc.analysis, spof)
        except Exception as exc:
            raise HTTPException(422, f"the scenario could not be applied: {exc}") from exc
        a.svc.recorder.record(
            "simulation",
            "run",
            duration_ms=(time.perf_counter() - t0) * 1000,
            value=len(strategies),
            entities=view.node_count(),
        )
        request = {
            **body.model_dump(exclude={"expected_row_version"}),
            "replacement_id_resolved": spec.replacement_id,
        }
        return res, view.version, request

    @api.post("/api/simulations", status_code=201)
    def create_simulation(body: SimBody, user: Simulator) -> dict[str, Any]:
        a = A()
        res, version, request = _sim_run(body)
        sid = a.svc.simulations.insert(
            title=body.title or f"Replace {a.svc.graph.load().node(body.target).name}",
            base_version=version,
            request=request,
            strategies=[s["key"] for s in res["strategies"]],
            result=res,
            result_hash=res["result_hash"],
            config_hash=a.svc.analysis.content_hash,
            created_by=user["username"],
        )
        a.svc.audit.record(
            user["username"],
            "simulation.created",
            "simulation",
            str(sid),
            {"base_version": version, "result_hash": res["result_hash"]},
        )
        return {"simulation_id": sid, **res}

    @api.put("/api/simulations/{sid}")
    def update_simulation(sid: int, body: SimBody, user: Simulator) -> dict[str, Any]:
        a = A()
        if body.expected_row_version is None:
            raise HTTPException(422, "expected_row_version is required to edit a simulation")
        res, version, request = _sim_run(body)
        rv = a.svc.simulations.update(
            sid,
            body.expected_row_version,
            title=body.title or "Simulation",
            base_version=version,
            request=request,
            strategies=[s["key"] for s in res["strategies"]],
            result=res,
            result_hash=res["result_hash"],
            config_hash=a.svc.analysis.content_hash,
        )
        a.svc.audit.record(
            user["username"], "simulation.updated", "simulation", str(sid), {"row_version": rv}
        )
        return {"simulation_id": sid, "row_version": rv, **res}

    @api.get("/api/simulations")
    def simulations(_: Reader) -> list[dict[str, Any]]:
        return A().svc.simulations.list_all()

    @api.get("/api/simulations/{sid}")
    def simulation(sid: int, _: Reader) -> dict[str, Any]:
        return A().svc.simulations.get(sid)

    # ---------------------------------------------------------- governance
    @api.get("/api/governance/conflicts")
    def governance_conflicts(_: Reader) -> list[dict[str, Any]]:
        a = A()
        return obligation_conflicts(a.svc, a.svc.graph.load())

    # ------------------------------------------------------------ analytics
    def _pcts(values: list[float]) -> dict[str, Any]:
        if not values:
            return {"n": 0}
        vs = sorted(values)
        p95 = vs[min(len(vs) - 1, round(0.95 * (len(vs) - 1)))]
        return {"n": len(vs), "median": statistics.median(vs), "p95": p95, "max": vs[-1]}

    @api.get("/api/analytics/summary")
    def analytics(_: Reader) -> dict[str, Any]:
        a = A()
        m = a.svc.metrics
        api_rows = m.query("api_request", limit=20000)
        by_route: dict[str, list[float]] = {}
        for r in api_rows:
            if r["duration_ms"] is not None:
                by_route.setdefault(r["name"], []).append(r["duration_ms"])
        routes = sorted(
            ({"route": k, **_pcts(v)} for k, v in by_route.items()), key=lambda x: -x["n"]
        )[:25]
        graph_rows = m.query("graph_analysis", limit=5000)
        llm_rows = m.query("llm_call", limit=5000)
        planner_rows = m.query("planner", limit=5000)
        ing_rows = m.query("ingestion", limit=5000)
        sim_rows = m.query("simulation", limit=2000)
        live_llm = [r for r in llm_rows if not r["tags"].get("cached")]
        cache_hits = sum(1 for r in planner_rows if r["tags"].get("cache") == "hit")
        cache_total = sum(1 for r in planner_rows if r["name"].startswith("assessment"))
        return {
            "api": {
                "routes": routes,
                "all": _pcts([r["duration_ms"] for r in api_rows if r["duration_ms"] is not None]),
                "errors": sum(1 for r in api_rows if (r["value"] or 0) >= 500),
            },
            "graph_analysis": {
                **_pcts([r["duration_ms"] for r in graph_rows]),
                "series": [
                    {"at": r["at"], "ms": r["duration_ms"], "kind": r["name"]}
                    for r in reversed(graph_rows[:100])
                ],
            },
            "simulation": _pcts([r["duration_ms"] for r in sim_rows]),
            "ai": {
                "calls": len(live_llm),
                "cached_calls": len(llm_rows) - len(live_llm),
                "latency": _pcts([r["duration_ms"] for r in live_llm]),
                "prompt_tokens": sum(r["tags"].get("prompt_tokens") or 0 for r in live_llm),
                "completion_tokens": sum(r["tags"].get("completion_tokens") or 0 for r in live_llm),
                "by_task": {
                    t: _pcts([r["duration_ms"] for r in live_llm if r["name"] == t])
                    for t in sorted({r["name"] for r in live_llm})
                },
                "status": a.ai.status(),
            },
            "cache": {
                "assessment_hits": cache_hits,
                "assessment_requests": cache_total,
                "assessment_hit_rate": round(cache_hits / cache_total, 3) if cache_total else None,
                "llm": a.svc.llm_cache.stats(),
                "graph": {"hits": a.svc.graph.cache_hits, "misses": a.svc.graph.cache_misses},
            },
            "ingestion": {
                "processed": sum(1 for r in ing_rows if r["name"] == "document_processed"),
                "failed": sum(1 for r in ing_rows if r["name"] == "document_failed"),
                "duplicates_skipped": sum(1 for r in ing_rows if r["name"] == "skipped_duplicate"),
                "unchanged_skipped": sum(1 for r in ing_rows if r["name"] == "skipped_unchanged"),
                "rejected": sum(1 for r in ing_rows if r["name"] == "rejected"),
                "latency": _pcts(
                    [r["duration_ms"] for r in ing_rows if r["name"] == "document_processed"]
                ),
            },
            "planner": {
                "requests": len(planner_rows),
                "by_outcome": {
                    k: sum(1 for r in planner_rows if r["name"] == k)
                    for k in sorted({r["name"] for r in planner_rows})
                },
            },
            "memory": {"peak_rss_mb": round(peak_rss_mb(), 1)},
            "metric_counts": m.counts(),
        }

    @api.get("/api/analytics/traces")
    def traces(_: Reader, limit: int = Query(30, le=200)) -> list[dict[str, Any]]:
        a = A()
        out = []
        for row in a.svc.assessments.list_all(limit=limit):
            full = a.svc.assessments.get(row["id"])
            out.append(
                {
                    "assessment_id": row["id"],
                    "title": row["title"],
                    "created_at": row["created_at"],
                    "trace": full["trace"],
                    "ai_status": (full.get("ai") or {}).get("status"),
                }
            )
        return out

    def _read_results(folder: Path) -> list[dict[str, Any]]:
        out = []
        if folder.exists():
            for p in sorted(folder.glob("*.json")):
                try:
                    out.append({"file": p.name, **json.loads(p.read_text())})
                except (OSError, ValueError):
                    continue
        return out

    @api.get("/api/analytics/benchmarks")
    def benchmarks(_: Reader) -> list[dict[str, Any]]:
        return _read_results(REPO_ROOT / "benchmarks" / "results")

    @api.get("/api/analytics/evaluation")
    def evaluation(_: Reader) -> list[dict[str, Any]]:
        return _read_results(REPO_ROOT / "evaluation" / "results")

    # ----------------------------------------------------------------- audit
    @api.get("/api/audit")
    def audit(
        _: Auditor,
        object_type: str | None = None,
        object_id: str | None = None,
        actor: str | None = None,
        limit: int = Query(200, le=1000),
    ) -> list[dict[str, Any]]:
        return A().svc.audit.list_all(
            object_type=object_type, object_id=object_id, actor=actor, limit=limit
        )

    @api.get("/api/users")
    def users(_: Admin) -> list[dict[str, Any]]:
        return A().svc.users.list_all()

    # -------------------------------------------------------------- frontend
    dist = REPO_ROOT / "frontend" / "dist"
    if dist.exists():
        api.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @api.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str) -> FileResponse:
            candidate = (dist / full_path).resolve()
            if full_path and candidate.is_file() and dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    return api


app = create_app()
