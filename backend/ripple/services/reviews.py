"""Human review decisions. Every decision is a versioned graph change plus an audit record."""

from __future__ import annotations

from typing import Any

from ripple.domain.model import (
    Criticality,
    EntityType,
    Redundancy,
    RelationType,
    VerificationStatus,
)
from ripple.persistence.graph_store import (
    AddEvidence,
    ChangeSet,
    DeleteRelationship,
    Mutation,
    PutEntity,
    PutRelationship,
    StoreError,
    slugify,
)
from ripple.services.container import Services


class ReviewError(StoreError):
    status_code = 422


ACTIONS = {
    "inferred_relationship": ("confirm", "reject"),
    "conflict": ("keep", "remove", "dismiss"),
    "ambiguous_entity": ("merge", "create", "dismiss"),
    "new_entity": ("create", "dismiss"),
    "unresolved_reference": ("dismiss",),
    "uncertain_statement": ("create_relationship", "dismiss"),
    "invalid_record": ("dismiss",),
    "injection_suspected": ("acknowledge",),
}


class ReviewService:
    def __init__(self, svc: Services) -> None:
        self.svc = svc

    def decide(
        self, item_id: int, action: str, actor: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        params = params or {}
        item = self.svc.reviews.get(item_id)
        if item["status"] != "open":
            raise ReviewError("this review item has already been resolved")
        allowed = ACTIONS.get(item["kind"], ())
        if action not in allowed:
            raise ReviewError(
                f"action '{action}' is not valid for {item['kind']}; use one of {', '.join(allowed)}"
            )
        p = item["payload"]
        ops: list[Mutation] = []
        status = "accepted"
        kind = item["kind"]
        if kind == "inferred_relationship":
            key = (p["source"], p["target"], RelationType(p["relation"]))
            if action == "confirm":
                ops.append(
                    PutRelationship(
                        *key,
                        status=VerificationStatus.CONFIRMED,
                        manually_confirmed=True,
                        merge=True,
                    )
                )
            else:
                ops.append(DeleteRelationship(p["relationship_id"]))
                status = "rejected"
        elif kind == "conflict":
            key = (p["source"], p["target"], RelationType(p["relation"]))
            if action == "keep":
                strength = params.get("strength", p.get("asserted"))
                ops.append(
                    PutRelationship(
                        *key,
                        status=VerificationStatus.CONFIRMED,
                        manually_confirmed=True,
                        strength=strength if isinstance(strength, int) else None,
                        merge=True,
                    )
                )
            elif action == "remove":
                ops.append(DeleteRelationship(p["relationship_id"]))
                status = "rejected"
            else:
                status = "dismissed"
        elif kind == "ambiguous_entity":
            if action == "merge":
                target = params.get("entity_id") or (
                    p["candidates"][0][0] if p.get("candidates") else None
                )
                if not target:
                    raise ReviewError("choose the existing entity to merge into")
                row = self.svc.graph.entity_row(target)
                ops.append(
                    PutEntity(
                        id=target,
                        name=row["name"],
                        type=EntityType(row["type"]),
                        aliases=(p["name"],),
                        merge=True,
                    )
                )
            elif action == "create":
                ops.append(
                    PutEntity(
                        id=None,
                        name=p["name"],
                        type=EntityType(params.get("type", p["type"])),
                        criticality=Criticality(p["criticality"]) if p.get("criticality") else None,
                        redundancy=Redundancy(p["redundancy"]) if p.get("redundancy") else None,
                        aliases=tuple(p.get("aliases", [])),
                        attributes=dict(p.get("attributes", {})),
                    )
                )
            else:
                status = "dismissed"
        elif kind == "new_entity":
            if action == "create":
                ops.append(
                    PutEntity(
                        id=None,
                        name=params.get("name", p["name"]),
                        type=EntityType(params.get("type", p["guessed_type"])),
                    )
                )
            else:
                status = "dismissed"
        elif kind == "uncertain_statement" and action == "create_relationship":
            try:
                key = (params["source"], params["target"], RelationType(params["relation"]))
            except (KeyError, ValueError) as exc:
                raise ReviewError("source, target and relation are required") from exc
            ops.append(
                PutRelationship(
                    *key, status=VerificationStatus.CONFIRMED, manually_confirmed=True, merge=True
                )
            )
            if p.get("passage_id"):
                pas = self.svc.docs.passage(p["passage_id"])
                ops.append(
                    AddEvidence(
                        "manual",
                        relationship=key,
                        document_version_id=pas["document_version_id"] if pas else None,
                        passage_id=p["passage_id"],
                        quote=p.get("quote", ""),
                    )
                )
        else:
            status = "dismissed" if action == "dismiss" else "acknowledged"
        version = None
        if ops:
            res = self.svc.graph.commit(
                ChangeSet(
                    self.svc.graph.current_version(),
                    actor,
                    "review",
                    f"review #{item_id}: {action}",
                    tuple(ops),
                )
            )
            version = res.version
        self.svc.reviews.resolve(
            item_id, status, actor, {"action": action, "params": params, "graph_version": version}
        )
        self.svc.audit.record(
            actor,
            f"review.{action}",
            "review_item",
            str(item_id),
            {"kind": kind, "graph_version": version},
        )
        return {"status": status, "graph_version": version}


def new_entity_id(name: str) -> str:
    return slugify(name)
