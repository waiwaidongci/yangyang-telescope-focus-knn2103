"""断网恢复后的原批次合并，以及与交接刻度的一致性核对。

恢复后所有站在线、原始扫描齐备，按锁定的同一份近邻数和测距办法重算全库。
已交接星位必须与合库结果逐项一致（focus_steps / preset_step / review / 近邻来源），
若出现偏差说明交接证明或批次被改动，按不合规处理并回报，而不是悄悄覆盖。
"""
from src.domain.federation.contract import CONDITION_FIELDS, EpochInput
from src.domain.federation.estimator import estimate_targets, record_dict
from src.domain.federation.partition import _online_reference, _pending_targets


def merge_epoch(epoch: EpochInput):
    """全车队原批次合并：用完整参考库对所有待估星位复算。"""
    from src.domain.federation.contract import validate_epoch

    stations = validate_epoch(epoch)
    if any(not station.online for station in stations):
        raise ValueError("Merge requires every station back online with its locked batch.")
    k = epoch.parameters.neighbors
    reference = _online_reference(stations)
    targets = _pending_targets(stations)
    estimates = estimate_targets(reference, targets, k)

    records = [record_dict(estimate) for estimate in estimates]
    lineage = {
        estimate.scan_id: {
            "stations_used": sorted({neighbor.station_id for neighbor in estimate.neighbors}),
            "neighbor_scan_ids": [neighbor.scan_id for neighbor in estimate.neighbors],
            "neighbor_stations": [neighbor.station_id for neighbor in estimate.neighbors],
        }
        for estimate in estimates
    }
    return {
        "tour_id": epoch.tour_id,
        "epoch": epoch.epoch,
        "parameters": epoch.parameters.model_dump(),
        "reference_count": len(reference),
        "target_count": len(targets),
        "records": records,
        "lineage": lineage,
    }


def recover_epoch(epoch: EpochInput, handoff_plan):
    """恢复后合并，并核对断网期间已交接星位与合库结果一致。

    返回合库结果加一份 reconciliation：每个已交接星位标注 consistent 或 mismatch，
    并补齐延后星位（deferred）的最终估计。
    """
    merged = merge_epoch(epoch)
    merged_by_id = {record["id"]: record for record in merged["records"]}
    merged_neighbors = merged["lineage"]

    reconciliation = []
    mismatches = []
    for item in handoff_plan.get("handoff", []):
        scan_id = item["id"]
        merged_record = merged_by_id.get(scan_id)
        handoff_record = item["estimate"]
        consistent = (
            merged_record is not None
            and _comparable(merged_record) == _comparable(handoff_record)
            and [neighbor["scan_id"] for neighbor in item["neighbors"]]
            == merged_neighbors[scan_id]["neighbor_scan_ids"]
        )
        reconciliation.append({
            "id": scan_id,
            "station_id": item["station_id"],
            "consistent": consistent,
            "handoff": handoff_record,
            "merged": merged_record,
        })
        if not consistent:
            mismatches.append(scan_id)

    handoff_ids = {item["id"] for item in handoff_plan.get("handoff", [])}
    deferred_resolved = [
        record for record in merged["records"] if record["id"] not in handoff_ids
    ]
    return {
        **merged,
        "reconciliation": reconciliation,
        "all_consistent": not mismatches,
        "mismatch_ids": mismatches,
        "deferred_resolved": deferred_resolved,
    }


def _comparable(record):
    """仅比较交接刻度与复扫判定相关字段。"""
    return {key: record[key] for key in (
        "focus_steps", "preset_step", "nearest_scan_id",
        "furthest_neighbor_distance", "neighbor_spread_steps", "review",
    )}


def condition_footprint(epoch: EpochInput):
    """回读每个站锁定的测况范围与批次指纹，供缺站依据存档。"""
    return [
        {
            "station_id": station.station_id,
            "batch_id": station.batch_id,
            "batch_sha256": station.batch_sha256,
            "online": station.online,
            "condition_range": station.condition_range.model_dump(),
            "scan_count": len(station.scans),
            "condition_fields": list(CONDITION_FIELDS),
        }
        for station in epoch.stations
    ]
