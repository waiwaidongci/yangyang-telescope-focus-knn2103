"""服务层测试：用内存假连接替代 PostgreSQL，验证幂等、恢复与回读。"""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from src.schemas.federation import FederationEpochRequest
from tests.federation_factories import epoch, grid_scans, scan, station
from src.domain.federation.contract import ConditionRange


ACTOR = uuid4()


def unwrap(value):
    """真实 psycopg 读回 Jsonb 时返回普通 Python 类型；假连接在此模拟该行为。"""
    if isinstance(value, Jsonb):
        return value.obj
    return value


class FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    def __init__(self, store):
        self.store = store

    def execute(self, sql, args=()):
        store = self.store
        compact = " ".join(sql.split())
        if compact.startswith("INSERT INTO federation_handoffs"):
            (hid, tour, ep, actor, key, params, snapshot, sha, plan) = args
            for row in store.values():
                if row["request_key"] == key and row["created_by"] == actor:
                    return FakeResult([])
            store[hid] = {
                "id": hid, "tour_id": tour, "epoch": ep, "created_by": actor,
                "request_key": key, "parameters": unwrap(params),
                "station_snapshot": unwrap(snapshot),
                "input_sha256": sha, "state": "handoff_issued", "plan": unwrap(plan),
                "recovery": None, "created_at": "t0", "recovered_at": None,
            }
            return FakeResult([{"id": hid}])
        if "SELECT id, tour_id" in compact and "WHERE created_by" in compact:
            actor, key = args
            row = next((r for r in store.values()
                        if r["request_key"] == key and r["created_by"] == actor), None)
            return FakeResult([row] if row else [])
        if compact.startswith("SELECT * FROM federation_handoffs WHERE id=%s FOR UPDATE"):
            return FakeResult([store.get(args[0])])
        if compact.startswith("SELECT * FROM federation_handoffs WHERE id=%s"):
            return FakeResult([store.get(args[0])])
        if compact.startswith("UPDATE federation_handoffs SET state='recovered'"):
            recovery, hid = args
            row = store.get(hid)
            if row and row["state"] == "handoff_issued":
                row.update(state="recovered", recovery=unwrap(recovery), recovered_at="t1")
                return FakeResult([{"id": hid}])
            return FakeResult([])
        if compact.startswith("SELECT id, tour_id") and "ORDER BY" in compact:
            rows = list(store.values())
            if "WHERE tour_id=%s" in compact:
                tour = args[0]
                rows = [r for r in rows if r["tour_id"] == tour]
            return FakeResult(rows)
        # 审计写入等忽略。
        return FakeResult([])


class FakePool:
    def __init__(self):
        self.store = {}

    def connection(self):
        outer = self

        class _CM:
            def __enter__(self):
                return FakeConn(outer.store)

            def __exit__(self, *exc):
                return False

        return _CM()


def focus(temp, elevation, filter_index):
    return 2100 + 5 * temp + 1.4 * elevation + 37 * filter_index


def _build_snapshots():
    a = grid_scans("station-a", range(-15, 5, 3), range(20, 70, 8), focus)
    b = grid_scans("station-b", range(10, 35, 3), range(20, 70, 8), focus)
    pending_far = [scan("station-a", 700, -12.0, 25.0, 0, 0.0, observed=0)]
    pending_near = [scan("station-a", 710, 7.0, 45.0, 0, 0.0, observed=0)]
    online_scans = a + pending_far + pending_near
    b_range = ConditionRange(
        tube_c=(min(s.tube_c for s in b), max(s.tube_c for s in b)),
        elevation_deg=(min(s.elevation_deg for s in b), max(s.elevation_deg for s in b)),
        filter_index=(0, 0),
    )
    partitioned = epoch(
        "tour-svc",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", [], online=False, condition_range=b_range)],
        neighbors=5,
    )
    full = epoch(
        "tour-svc",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", b, online=True)],
        neighbors=5,
    )
    return partitioned, full, "station-a-s700", "station-a-s710"


@pytest.fixture()
def service(monkeypatch):
    fake_pool = FakePool()
    monkeypatch.setattr("src.services.federation.pool", fake_pool)
    monkeypatch.setattr("src.services.federation.write_allowed", lambda *a, **k: True)
    from src.services import federation as svc

    return svc, fake_pool


def test_idempotent_retry_does_not_reissue_handoff(service):
    svc, fake_pool = service
    partitioned, _, far_id, _ = _build_snapshots()
    request = FederationEpochRequest(epoch=partitioned)

    first = svc.submit_handoff(request, ACTOR, "key-1")
    second = svc.submit_handoff(request, ACTOR, "key-1")

    assert first["id"] == second["id"]
    assert len(fake_pool.store) == 1  # 补报重试没有产生第二条交接
    handed = {item["id"] for item in first["plan"]["handoff"]}
    assert handed == {far_id}
    assert first["plan"]["deferred"][0]["id"] == "station-a-s710"
    assert first["input_sha256"] == second["input_sha256"]


def test_same_key_different_snapshot_conflicts(service):
    from src.errors import Problem

    svc, _ = service
    partitioned, full, _, _ = _build_snapshots()
    svc.submit_handoff(FederationEpochRequest(epoch=partitioned), ACTOR, "key-2")
    with pytest.raises(Problem) as exc:
        svc.submit_handoff(FederationEpochRequest(epoch=full), ACTOR, "key-2")
    assert exc.value.code == "request_key_conflict"


def test_recovery_reconciles_and_is_idempotent(service):
    svc, fake_pool = service
    partitioned, full, far_id, near_id = _build_snapshots()
    handoff = svc.submit_handoff(FederationEpochRequest(epoch=partitioned), ACTOR, "key-3")

    # 断网快照仍含离线站，直接恢复应被拒绝（需要原批次回齐）。
    from src.errors import Problem

    with pytest.raises(Problem) as exc:
        svc.recover_handoff(handoff["id"], ACTOR)
    assert exc.value.code == "recovery_blocked"

    # 用回齐后的原批次快照覆盖存储快照，再恢复。
    stored = fake_pool.store[handoff["id"]]
    stored["station_snapshot"] = [station.model_dump() for station in full.stations]
    recovered = svc.recover_handoff(handoff["id"], ACTOR)
    assert recovered["state"] == "recovered"
    assert recovered["recovery"]["all_consistent"] is True
    assert {r["id"] for r in recovered["recovery"]["reconciliation"]} == {far_id}
    assert near_id in {r["id"] for r in recovered["recovery"]["deferred_resolved"]}

    # 重复恢复回读同一份结果，不重算、不新增记录。
    again = svc.recover_handoff(handoff["id"], ACTOR)
    assert again["recovery"] == recovered["recovery"]
    assert len(fake_pool.store) == 1


def test_lineage_readback_lists_stations_and_missing_evidence(service):
    svc, _ = service
    partitioned, full, far_id, near_id = _build_snapshots()
    handoff = svc.submit_handoff(FederationEpochRequest(epoch=partitioned), ACTOR, "key-4")

    handed_lineage = svc.read_lineage(handoff["id"], far_id)
    assert handed_lineage["phase"] == "handoff"
    assert handed_lineage["stations_used"] == ["station-a"]
    assert len(handed_lineage["neighbors"]) == 5
    evidence = handed_lineage["missing_station_evidence"]
    assert evidence[0]["station_id"] == "station-b"
    assert evidence[0]["rules_out"] is True
    assert set(evidence[0]["condition_range"]) == {
        "tube_c", "elevation_deg", "filter_index"}

    deferred_lineage = svc.read_lineage(handoff["id"], near_id)
    assert deferred_lineage["phase"] == "deferred"
    assert "station-b" in deferred_lineage["blocking_stations"]


def test_merge_preview_matches_handed_off_estimate(service):
    svc, _ = service
    partitioned, full, far_id, _ = _build_snapshots()
    handoff = svc.submit_handoff(FederationEpochRequest(epoch=partitioned), ACTOR, "key-5")
    preview = svc.merge_preview(FederationEpochRequest(epoch=full))
    merged_by_id = {r["id"]: r for r in preview["records"]}
    handed = next(item for item in handoff["plan"]["handoff"] if item["id"] == far_id)
    assert handed["estimate"] == merged_by_id[far_id]


def test_missing_idempotency_key_rejected(service):
    from src.errors import Problem

    svc, _ = service
    partitioned, _, _, _ = _build_snapshots()
    with pytest.raises(Problem) as exc:
        svc.submit_handoff(FederationEpochRequest(epoch=partitioned), ACTOR, None)
    assert exc.value.code == "idempotency_key_required"
