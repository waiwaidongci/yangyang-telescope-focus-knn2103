from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query

from src.enums import Role
from src.principal import current_user, require
from src.schemas.federation import FederationEpochRequest, FederationHandoffDetail, FederationHandoffItem
from src.services import federation


router = APIRouter(prefix="/federation/handoffs", tags=["Multi-station federation"])


@router.post("", response_model=FederationHandoffDetail, status_code=201)
def issue_handoff(
    data: FederationEpochRequest,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=96)],
    user=Depends(require(Role.ANALYST)),
):
    """锁定各站批次与测况范围，签发断网交接计划；补报重试凭同一幂等键不重复发。"""
    return federation.submit_handoff(data, user["id"], key)


@router.get("", response_model=list[FederationHandoffItem])
def list_handoffs(
    tour_id: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return federation.list_handoffs(tour_id, limit, offset)


@router.get("/{handoff_id}", response_model=FederationHandoffDetail)
def read_handoff(handoff_id: UUID, _user=Depends(current_user)):
    return federation.detail(handoff_id)


@router.post("/{handoff_id}/recover", response_model=FederationHandoffDetail)
def recover(handoff_id: UUID, user=Depends(require(Role.ANALYST))):
    """断网恢复后用原批次合并复算并对账；重复恢复回读既有结果，不重算覆盖。"""
    return federation.recover_handoff(handoff_id, user["id"])


@router.get("/{handoff_id}/positions/{scan_id}/lineage")
def position_lineage(
    handoff_id: UUID,
    scan_id: Annotated[str, Path(min_length=1, max_length=48)],
    _user=Depends(current_user),
):
    """回读每个星位用到的站、近邻来源与当时的缺站依据。"""
    return federation.read_lineage(handoff_id, scan_id)


@router.post("/merge-preview")
def merge_preview(data: FederationEpochRequest, _user=Depends(current_user)):
    """只读的合库预览，不落库、不发交接，用于核对口径。"""
    return federation.merge_preview(data)
