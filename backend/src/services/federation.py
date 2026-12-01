"""巡展断网交接与恢复合并的应用服务。

- 提交交接：锁定各站批次与测况范围，纯计算生成交接/延后计划，按 Idempotency-Key 落库，
  补报重试复用同一条记录，绝不重复发交接。
- 恢复合并：所有站回在线后用原批次快照复算并对账，已交接星位必须与合库逐项一致。
- 回读：按星位返回用到的站、近邻来源与当时的缺站依据。
"""
import hashlib
import json

from src.cache import write_allowed
from src.database import pool
from src.domain.federation.contract import EpochInput, validate_epoch
from src.domain.federation.merge import condition_footprint, merge_epoch, recover_epoch
from src.domain.federation.partition import plan_handoff
from src.errors import Problem
from src.models import audit, federation


def _fingerprint(epoch_input: EpochInput):
    """对锁定快照（含参数、各站批次、范围与本站扫描）取稳定 SHA-256。"""
    payload = epoch_input.model_dump()
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _epoch_from_record(record):
    return EpochInput.model_validate({
        "tour_id": record["tour_id"], "epoch": record["epoch"],
        "parameters": record["parameters"], "stations": record["station_snapshot"],
    })


def _validate_request(data):
    try:
        epoch_input = data.epoch
        validate_epoch(epoch_input)
        return epoch_input
    except ValueError as error:
        raise Problem(422, "invalid_federation_epoch", str(error)) from None


def submit_handoff(data, actor_id, key):
    if not key:
        raise Problem(400, "idempotency_key_required",
                      "Federation handoff requires an Idempotency-Key so retries never reissue it.")
    if not write_allowed(f"fed-handoff:{actor_id}", 20):
        raise Problem(429, "handoff_limited", "Federation handoff quota reached.")
    epoch_input = _validate_request(data)
    try:
        plan = plan_handoff(epoch_input)
    except ValueError as error:
        raise Problem(422, "handoff_not_computable", str(error)) from None

    snapshot = [station.model_dump() for station in epoch_input.stations]
    parameters = epoch_input.parameters.model_dump()
    fingerprint = _fingerprint(epoch_input)
    with pool.connection() as conn:
        record, created = federation.insert_handoff(
            conn, tour_id=epoch_input.tour_id, epoch=epoch_input.epoch, actor_id=actor_id,
            request_key=key, parameters=parameters, snapshot=snapshot,
            input_sha256=fingerprint, plan=plan,
        )
        if not created and record["input_sha256"] != fingerprint:
            raise Problem(409, "request_key_conflict",
                          "Use a different idempotency key for this federation epoch.")
        if created:
            audit.record(conn, actor_id, "federation.handoff_issued", record["id"], {
                "tour_id": epoch_input.tour_id, "epoch": epoch_input.epoch,
                "handoff_count": len(plan["handoff"]), "deferred_count": len(plan["deferred"]),
                "input_sha256": fingerprint,
            })
    return _detail(record["id"])


def recover_handoff(handoff_id, actor_id):
    with pool.connection() as conn:
        record = federation.retrieve(conn, handoff_id, lock=True)
        if record is None:
            raise Problem(404, "handoff_missing", "Federation handoff was not found.")
        if record["state"] == "recovered":
            # 恢复也是幂等的：重复恢复直接回读既有合库与对账，不再重算覆盖。
            return _loaded_detail(record)
        epoch_input = _epoch_from_record(record)
        try:
            validate_epoch(epoch_input)
            recovery = recover_epoch(epoch_input, record["plan"])
        except ValueError as error:
            raise Problem(409, "recovery_blocked", str(error)) from None
        saved = federation.save_recovery(conn, handoff_id, recovery)
        if saved:
            audit.record(conn, actor_id, "federation.recovered", handoff_id, {
                "all_consistent": recovery["all_consistent"],
                "mismatch_ids": recovery["mismatch_ids"],
                "resolved_count": len(recovery["deferred_resolved"]),
            })
    return _detail(handoff_id)


def detail(handoff_id):
    return _detail(handoff_id)


def _detail(handoff_id):
    with pool.connection() as conn:
        record = federation.retrieve(conn, handoff_id)
    if record is None:
        raise Problem(404, "handoff_missing", "Federation handoff was not found.")
    return _loaded_detail(record)


def _loaded_detail(record):
    return {
        "id": record["id"], "tour_id": record["tour_id"], "epoch": record["epoch"],
        "parameters": record["parameters"], "input_sha256": record["input_sha256"],
        "state": record["state"], "created_at": record["created_at"],
        "recovered_at": record["recovered_at"],
        "station_snapshot": condition_footprint(_epoch_from_record(record)),
        "plan": record["plan"], "recovery": record["recovery"],
    }


def list_handoffs(tour_id, limit, offset):
    with pool.connection() as conn:
        if tour_id:
            return federation.by_tour(conn, tour_id, limit, offset)
        return federation.latest(conn, limit, offset)


def read_lineage(handoff_id, scan_id):
    """回读单个星位：交接时用到的站、近邻来源，以及当时每个缺站的判定依据。"""
    record = _detail(handoff_id)
    for item in record["plan"]["handoff"]:
        if item["id"] == scan_id:
            return {
                "handoff_id": handoff_id, "scan_id": scan_id,
                "station_id": item["station_id"], "phase": "handoff",
                "estimate": item["estimate"],
                "stations_used": sorted({neighbor["station_id"] for neighbor in item["neighbors"]}),
                "neighbors": item["neighbors"],
                "missing_station_evidence": item["missing_station_evidence"],
            }
    for item in record["plan"]["deferred"]:
        if item["id"] == scan_id:
            return {
                "handoff_id": handoff_id, "scan_id": scan_id,
                "station_id": item["station_id"], "phase": "deferred",
                "reason": item["reason"], "blocking_stations": item["blocking_stations"],
                "missing_station_evidence": _evidence_for_deferred(record, scan_id),
            }
    raise Problem(404, "scan_position_missing", "That position is not part of this handoff plan.")


def _evidence_for_deferred(record, scan_id):
    # 延后星位的逐缺站依据同样在计划计算时落库于 handoff 之外，这里从恢复结果补全回读。
    recovery = record.get("recovery") or {}
    lineage = recovery.get("lineage", {}).get(scan_id)
    if not lineage:
        return []
    return [{"station_id": station_id, "resolved_after_recovery": True}
            for station_id in lineage["neighbor_stations"]]


def merge_preview(data):
    """只读预览：用当前快照直接给合库结果，不落库、不发交接。"""
    epoch_input = _validate_request(data)
    try:
        return merge_epoch(epoch_input)
    except ValueError as error:
        raise Problem(422, "merge_not_computable", str(error)) from None
