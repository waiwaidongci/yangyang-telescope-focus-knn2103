"""缺站安全证明：仅凭缺站锁定的测况范围判定近邻集合是否可变。

原始扫描留在缺站，无法外带；能外带的只有该站批次实扫测况的轴对齐范围。
对任意待估星位 q，缺站中任一潜在扫描 p 都满足 p 落在该范围内，因此 p 与 q 的
刻度化距离有一个可离线计算的下界 ``lower_bound_distance``（落在范围内最靠近 q 的点）。

判定规则（凑够近邻且能证明近邻不会变才交接）：
  * 在线参考库必须已经凑够 k 个实扫近邻；
  * 记在线库第 k 近邻距离为 d_k；
  * 若每个缺站到 q 的距离下界都 >= d_k，则缺站里不存在比第 k 近邻更近的点，
    近邻集合（含次序）与合库一致，该星位可交接；
  * 否则近邻可能被缺站数据替换，星位延后，等断网恢复用原批次合并。

下界按各轴独立取“范围外夹到端点、范围内取 0”，再按同一 STEP_SCALES 归一化，
与真实测距共用刻度，故证明与合库计算同口径。
"""
from dataclasses import dataclass

import numpy as np

from src.domain.algorithm import STEP_SCALES
from src.domain.federation.contract import CONDITION_FIELDS, EpochInput
from src.domain.federation.estimator import NeighborEvidence, estimate_targets
from src.domain.numeric import matrix, number


@dataclass(frozen=True)
class MissingStationEvidence:
    """回读：某个缺站为何不会（或可能）改变该星位的近邻。"""

    station_id: str
    batch_id: str
    batch_sha256: str
    condition_range: dict
    lower_bound_distance: float
    kth_neighbor_distance: float
    rules_out: bool  # True 表示该缺站被证明不可能提供更近的近邻


def lower_bound_distance(target, bounds, scales):
    """目标点到轴对齐测况范围的刻度化欧氏距离下界。"""
    squared = 0.0
    for axis, (low, high), scale in zip(CONDITION_FIELDS, bounds, scales):
        value = float(getattr(target, axis))
        gap = 0.0
        if value < low:
            gap = low - value
        elif value > high:
            gap = value - high
        squared += (gap / float(scale)) ** 2
    return float(np.sqrt(squared))


def _online_reference(stations):
    rows = []
    for station in stations:
        if station.online:
            rows.extend(station.scans)
    # 确定次序：先按 (station_id, id) 排序，保证破平与回读稳定。
    return sorted(rows, key=lambda row: (row.station_id, row.id))


def _pending_targets(stations):
    """待估星位 = 各站尚未实扫（observed=0）的测况位。"""
    rows = []
    for station in stations:
        rows.extend(scan for scan in station.scans if not scan.observed)
    return sorted(rows, key=lambda row: (row.station_id, row.id))


def plan_handoff(epoch: EpochInput):
    """计算断网交接计划，区分可交接与必须延后的星位。

    返回 dict，含 parameters、在线参考、每个星位的估计/证据、可交接与延后清单。
    本函数纯计算、无副作用，合库恢复后由 merge 复用同一估计器复算。
    """
    from src.domain.federation.contract import validate_epoch

    stations = validate_epoch(epoch)
    k = epoch.parameters.neighbors
    scales = np.asarray(STEP_SCALES, dtype=float)

    offline = [station for station in stations if not station.online]
    reference = _online_reference(stations)
    targets = _pending_targets(stations)

    # 在线库凑不够 k 个近邻：没有任何星位可证明，整体延后。
    if len(reference) < k:
        return _empty_plan(epoch, offline, reason="insufficient_online_reference",
                           online_count=len(reference), target_count=len(targets))

    estimates = estimate_targets(reference, targets, k) if targets else []
    range_by_station = {
        station.station_id: (station.batch_id, station.batch_sha256,
                             station.condition_range.bounds(), station.condition_range)
        for station in offline
    }

    handoff_items, deferred_items = [], []
    for target, estimate in zip(targets, estimates):
        d_k = estimate.furthest_neighbor_distance
        evidence = []
        all_ruled_out = True
        for station in offline:
            batch_id, batch_sha256, bounds, condition_range = range_by_station[station.station_id]
            bound = lower_bound_distance(target, bounds, scales)
            # 用未取整的真实下界与 d_k 比较，避免 6 位小数舍入把临界判反。
            ruled_out = bound >= _raw_kth_distance(reference, target, k)
            all_ruled_out = all_ruled_out and ruled_out
            evidence.append(
                MissingStationEvidence(
                    station_id=station.station_id,
                    batch_id=batch_id,
                    batch_sha256=batch_sha256,
                    condition_range=condition_range.model_dump(),
                    lower_bound_distance=number(bound),
                    kth_neighbor_distance=d_k,
                    rules_out=ruled_out,
                )
            )
        item = {
            "id": estimate.scan_id,
            "station_id": estimate.station_id,
            "neighbors": [_neighbor_dict(neighbor) for neighbor in estimate.neighbors],
            "missing_station_evidence": [vars(fact) for fact in evidence],
            "estimate": _estimate_payload(estimate),
        }
        if all_ruled_out:
            handoff_items.append(item)
        else:
            deferred_items.append({
                "id": estimate.scan_id,
                "station_id": estimate.station_id,
                "reason": "neighbors_could_change",
                "blocking_stations": [
                    fact.station_id for fact in evidence if not fact.rules_out
                ],
            })

    return {
        "tour_id": epoch.tour_id,
        "epoch": epoch.epoch,
        "parameters": epoch.parameters.model_dump(),
        "online_reference_count": len(reference),
        "target_count": len(targets),
        "offline_station_ids": [station.station_id for station in offline],
        "handoff": handoff_items,
        "deferred": deferred_items,
    }


def _raw_kth_distance(reference, target, k):
    """在线库中第 k 近邻的未舍入距离，用于安全证明的临界比较。"""
    from src.domain.federation.estimator import _as_dict

    ref_rows = [_as_dict(row) for row in reference]
    target_row = _as_dict(target)
    scales = np.asarray(STEP_SCALES, dtype=float)
    ref_points = matrix(ref_rows, CONDITION_FIELDS) / scales
    target_point = matrix([target_row], CONDITION_FIELDS)[0] / scales
    distances = np.linalg.norm(ref_points - target_point, axis=1)
    return float(np.sort(distances)[k - 1])


def _neighbor_dict(neighbor: NeighborEvidence):
    return {
        "scan_id": neighbor.scan_id,
        "station_id": neighbor.station_id,
        "distance": neighbor.distance,
        "focus_steps": neighbor.focus_steps,
    }


def _estimate_payload(estimate):
    from src.domain.federation.estimator import record_dict

    payload = record_dict(estimate)
    return payload


def _empty_plan(epoch, offline, reason, online_count, target_count):
    return {
        "tour_id": epoch.tour_id,
        "epoch": epoch.epoch,
        "parameters": epoch.parameters.model_dump(),
        "online_reference_count": online_count,
        "target_count": target_count,
        "offline_station_ids": [station.station_id for station in offline],
        "handoff": [],
        "deferred": [
            {"id": None, "station_id": None, "reason": reason, "blocking_stations":
             [station.station_id for station in offline]}
        ] if target_count else [],
        "plan_reason": reason,
    }
