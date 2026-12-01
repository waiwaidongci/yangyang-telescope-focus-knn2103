"""Multi-station, partition-tolerant federated handoff.

原始扫描留在各站（:mod:`src.domain.federation.contract` 中的 :class:`StationScan`）。
合库与断网交接共用同一套距离加权近邻估计（:mod:`src.domain.federation.estimator`），
缺站时由 :mod:`src.domain.federation.partition` 用缺站测况范围给出可证明的近邻不变判定，
因此交接刻度与复扫判定同合库计算一致（:mod:`src.domain.federation.consistency` 负责校验）。
"""

from src.domain.federation.contract import (
    CONDITION_FIELDS,
    SENSOR_FIELDS,
    ConditionRange,
    EpochInput,
    FederatedParameters,
    StationInput,
    StationScan,
)
from src.domain.federation.partition import MissingStationEvidence, plan_handoff
from src.domain.federation.merge import merge_epoch, recover_epoch

__all__ = [
    "CONDITION_FIELDS",
    "SENSOR_FIELDS",
    "ConditionRange",
    "EpochInput",
    "FederatedParameters",
    "StationInput",
    "StationScan",
    "MissingStationEvidence",
    "plan_handoff",
    "merge_epoch",
    "recover_epoch",
]
