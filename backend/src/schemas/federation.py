from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.domain.federation.contract import EpochInput


class FederationEpochRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    epoch: EpochInput


class FederationHandoffItem(BaseModel):
    id: UUID
    tour_id: str
    epoch: int
    parameters: dict[str, Any]
    input_sha256: str
    state: str
    created_at: datetime
    recovered_at: datetime | None


class FederationHandoffDetail(FederationHandoffItem):
    station_snapshot: list[dict[str, Any]]
    plan: dict[str, Any]
    recovery: dict[str, Any] | None
