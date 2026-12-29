from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from occupational_health.api.dependencies.auth import require_user
from occupational_health.api.schemas.evaluation import PrepareRequest, ReviewRequest
from occupational_health.api.schemas.search import SearchRequest
from occupational_health.core.errors import ApiError, success
from occupational_health.core.security import PrincipalData
from occupational_health.domain.enums import UserRole
from occupational_health.services.reporting.requirements import browse
from occupational_health.services.reporting.review import review
from occupational_health.services.reporting.workflow import ethanol_hint, prepare, writing_hint

router = APIRouter(prefix="/search", tags=["Search"])


@router.post("")
def search(
    request: Request,
    payload: SearchRequest,
    principal: PrincipalData = Depends(require_user),
) -> dict:
    if payload.include_raw and principal.role != UserRole.ADMIN:
        raise ApiError(403, "FORBIDDEN", "原文检索仅管理员可用")
    filters = payload.filters.model_dump()
    data = request.app.state.retrieval_service.search(
        principal,
        payload.query,
        payload.mode,
        payload.top_k,
        filters,
        payload.include_raw,
    )
    hint = writing_hint(payload.query, payload.filters.as_of)
    if hint:
        data["evaluation_plan"] = hint
    if guidance:=ethanol_hint(payload.query):
        data["limit_guidance"]=guidance
    return success(data)


@router.get("/requirements")
def standard_requirements(
    request: Request,
    keyword: str = Query("", max_length=120),
    as_of: str = Query("", max_length=32),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=40),
    _principal: PrincipalData = Depends(require_user),
) -> dict:
    return success(browse(request.app.state.retrieval_service, keyword, as_of, offset, limit))


@router.post("/evaluation")
def prepare_evaluation(
    request: Request,
    payload: PrepareRequest,
    principal: PrincipalData = Depends(require_user),
) -> dict:
    """Generate the entire worklist and retrieve a bounded page of candidate evidence."""
    return success(prepare(payload, request.app.state.retrieval_service, principal))


@router.post("/review")
def review_evaluation(
    request: Request,
    payload: ReviewRequest,
    _principal: PrincipalData = Depends(require_user),
) -> dict:
    """Rebuild the worklist and validate against current, masked published chunks."""
    return success(review(payload, request.app.state.chunk_review_service))
