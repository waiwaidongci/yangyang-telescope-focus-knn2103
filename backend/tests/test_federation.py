"""断网交接与合库一致性的核心性质测试。"""
import numpy as np
import pytest
from sklearn.neighbors import KNeighborsRegressor

from src.domain.algorithm import STEP_SCALES
from src.domain.federation.contract import ConditionRange
from src.domain.federation.estimator import estimate_targets
from src.domain.federation.merge import merge_epoch, recover_epoch
from src.domain.federation.partition import lower_bound_distance, plan_handoff
from tests.federation_factories import epoch, grid_scans, make_range, scan, station


def focus(temp, elevation, filter_index):
    return 2100 + 5 * temp + 1.4 * elevation + 37 * filter_index


def _two_station_library():
    # 站 A 覆盖低温区，站 B 覆盖高温区，留出若干待估星位。
    a = grid_scans("station-a", range(-15, 5, 3), range(20, 70, 8), focus)
    b = grid_scans("station-b", range(10, 35, 3), range(20, 70, 8), focus)
    return a, b


def test_estimator_matches_sklearn_distance_weighting():
    a, b = _two_station_library()
    reference = sorted(a + b, key=lambda r: (r.station_id, r.id))
    targets = [scan("station-a", 900, 0.0, 45.0, 0, 0.0, observed=0),
               scan("station-b", 901, 20.0, 33.0, 1, 0.0, observed=0)]
    k = 5
    estimates = estimate_targets(reference, targets, k)

    x = np.asarray([[s.tube_c, s.elevation_deg, s.filter_index] for s in reference]) / STEP_SCALES
    y = np.asarray([s.best_focus_steps for s in reference])
    model = KNeighborsRegressor(n_neighbors=k, weights="distance", algorithm="brute").fit(x, y)
    q = np.asarray([[s.tube_c, s.elevation_deg, s.filter_index] for s in targets]) / STEP_SCALES
    expected = model.predict(q)

    assert len(estimates) == 2
    for estimate, want in zip(estimates, expected):
        assert estimate.focus_steps == round(float(want), 6)
        assert estimate.preset_step == int(np.rint(want))
        assert len(estimate.neighbors) == k


def test_lower_bound_matches_actual_minimum_over_box():
    # 包围盒内的最近点距离下界，应等于盒内采样网格上的真实最小距离。
    target = scan("q", 1, 12.0, 50.0, 1, 0.0, observed=0)
    bounds = ((-5.0, 5.0), (20.0, 40.0), (0.0, 2.0))
    bound = lower_bound_distance(target, bounds, np.asarray(STEP_SCALES))

    scales = np.asarray(STEP_SCALES)
    actual = min(
        float(np.linalg.norm(
            (np.asarray([t, e, f]) - np.asarray([12.0, 50.0, 1.0])) / scales
        ))
        for t in np.linspace(-5, 5, 11)
        for e in np.linspace(20, 40, 11)
        for f in np.linspace(0, 2, 3)
    )
    # 目标在所有轴上都位于盒外，下界应等于最近角点距离，并 <= 任何盒内点。
    corner = float(np.linalg.norm(
        (np.asarray([5.0, 40.0, 1.0]) - np.asarray([12.0, 50.0, 1.0])) / scales
    ))
    assert bound == pytest.approx(corner, rel=1e-12)
    assert bound <= actual + 1e-9


def test_far_offline_station_does_not_block_handoff_and_matches_merge():
    a, b = _two_station_library()
    # 待估星位位于 A 的低温区，离 B 的高温范围很远。
    pending = [scan("station-a", 700, -12.0, 25.0, 0, 0.0, observed=0),
               scan("station-a", 701, -9.0, 30.0, 0, 0.0, observed=0)]
    online_scans = a + pending

    full_epoch = epoch(
        "tour-1",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", b, online=True)],
        neighbors=5,
    )
    merged = merge_epoch(full_epoch)
    merged_by_id = {r["id"]: r for r in merged["records"]}

    # 断网：B 离线，只外带其测况范围，扫描留站。
    b_range = ConditionRange(
        tube_c=(min(s.tube_c for s in b), max(s.tube_c for s in b)),
        elevation_deg=(min(s.elevation_deg for s in b), max(s.elevation_deg for s in b)),
        filter_index=(0, 0),
    )
    partitioned = epoch(
        "tour-1",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", [], online=False, condition_range=b_range)],
        neighbors=5,
    )
    plan = plan_handoff(partitioned)

    assert plan["offline_station_ids"] == ["station-b"]
    handed = {item["id"]: item for item in plan["handoff"]}
    assert set(handed) == {"station-a-s700", "station-a-s701"}
    assert plan["deferred"] == []

    # 交接刻度、最近来源、复扫判定必须与合库逐项一致。
    for scan_id, item in handed.items():
        assert item["estimate"] == merged_by_id[scan_id]
        used = {n["station_id"] for n in item["neighbors"]}
        assert used == {"station-a"}
        for fact in item["missing_station_evidence"]:
            assert fact["station_id"] == "station-b"
            assert fact["rules_out"] is True
            assert fact["lower_bound_distance"] >= fact["kth_neighbor_distance"]


def test_nearby_offline_station_defers_uncertain_positions():
    a, b = _two_station_library()
    # 待估星位夹在 A、B 两区之间，离线的 B 很可能提供更近的近邻。
    pending = [scan("station-a", 710, 7.0, 45.0, 0, 0.0, observed=0)]
    online_scans = a + pending
    b_range = ConditionRange(
        tube_c=(min(s.tube_c for s in b), max(s.tube_c for s in b)),
        elevation_deg=(min(s.elevation_deg for s in b), max(s.elevation_deg for s in b)),
        filter_index=(0, 0),
    )
    partitioned = epoch(
        "tour-2",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", [], online=False, condition_range=b_range)],
        neighbors=5,
    )
    plan = plan_handoff(partitioned)
    assert plan["handoff"] == []
    assert len(plan["deferred"]) == 1
    deferred = plan["deferred"][0]
    assert deferred["id"] == "station-a-s710"
    assert deferred["reason"] == "neighbors_could_change"
    assert "station-b" in deferred["blocking_stations"]

    # 恢复后合并能给出该星位的最终结果，且对账时它属于延后补算而非已交接。
    full_epoch = epoch(
        "tour-2",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", b, online=True)],
        neighbors=5,
    )
    recovered = recover_epoch(full_epoch, plan)
    assert recovered["all_consistent"] is True
    resolved_ids = {r["id"] for r in recovered["deferred_resolved"]}
    assert "station-a-s710" in resolved_ids


def test_reconciliation_detects_tampered_handoff():
    a, b = _two_station_library()
    pending = [scan("station-a", 720, -12.0, 25.0, 0, 0.0, observed=0)]
    online_scans = a + pending
    b_range = ConditionRange(
        tube_c=(min(s.tube_c for s in b), max(s.tube_c for s in b)),
        elevation_deg=(min(s.elevation_deg for s in b), max(s.elevation_deg for s in b)),
        filter_index=(0, 0),
    )
    plan = plan_handoff(epoch(
        "tour-3",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", [], online=False, condition_range=b_range)],
    ))
    # 篡改交接刻度，模拟与合库口径不符。
    plan["handoff"][0]["estimate"]["focus_steps"] += 999.0
    full_epoch = epoch(
        "tour-3",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", b, online=True)],
    )
    recovered = recover_epoch(full_epoch, plan)
    assert recovered["all_consistent"] is False
    assert plan["handoff"][0]["id"] in recovered["mismatch_ids"]


def test_insufficient_online_reference_defers_everything():
    a, _ = _two_station_library()
    few = a[:3]
    pending = [scan("station-a", 730, -10.0, 30.0, 0, 0.0, observed=0)]
    b_range = ConditionRange(tube_c=(10, 30), elevation_deg=(20, 60), filter_index=(0, 0))
    plan = plan_handoff(epoch(
        "tour-4",
        [station("station-a", "batch-a", few + pending, online=True),
         station("station-b", "batch-b", [], online=False, condition_range=b_range)],
        neighbors=5,
    ))
    assert plan["handoff"] == []
    assert plan["plan_reason"] == "insufficient_online_reference"


def test_offline_station_cannot_export_raw_scans():
    from src.domain.federation.contract import StationInput

    a, b = _two_station_library()
    leaking = StationInput(
        station_id="station-b", batch_id="batch-b", batch_sha256="sha-b-batch-0001",
        online=False, condition_range=make_range(b), scans=b,
    )
    with pytest.raises(ValueError, match="offline station cannot export"):
        plan_handoff(epoch(
            "tour-5",
            [station("station-a", "batch-a", a, online=True), leaking],
        ))


def test_full_recovery_reconciles_all_handed_off_positions():
    a, b = _two_station_library()
    pending_far = [scan("station-a", 740, -13.0, 22.0, 0, 0.0, observed=0),
                   scan("station-a", 741, -11.0, 26.0, 0, 0.0, observed=0)]
    pending_near = [scan("station-a", 742, 6.0, 40.0, 0, 0.0, observed=0)]
    online_scans = a + pending_far + pending_near
    b_range = ConditionRange(
        tube_c=(min(s.tube_c for s in b), max(s.tube_c for s in b)),
        elevation_deg=(min(s.elevation_deg for s in b), max(s.elevation_deg for s in b)),
        filter_index=(0, 0),
    )
    plan = plan_handoff(epoch(
        "tour-6",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", [], online=False, condition_range=b_range)],
        neighbors=5,
    ))
    handed_ids = {item["id"] for item in plan["handoff"]}
    assert handed_ids == {"station-a-s740", "station-a-s741"}

    full_epoch = epoch(
        "tour-6",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", b, online=True)],
        neighbors=5,
    )
    recovered = recover_epoch(full_epoch, plan)
    assert recovered["all_consistent"] is True
    assert {r["id"] for r in recovered["reconciliation"]} == handed_ids
    # 所有目标星位最终都在合库结果里。
    assert {r["id"] for r in recovered["records"]} == handed_ids | {"station-a-s742"}
    # 回读：每个星位用到的站。
    for scan_id in handed_ids:
        assert recovered["lineage"][scan_id]["stations_used"] == ["station-a"]


def test_epoch_rejects_duplicate_station_and_scan_ids():
    from src.domain.federation.contract import StationScan

    a, b = _two_station_library()
    # 归属 station-b，但 id 与 station-a 内某条冲突。
    colliding = StationScan(
        id=a[0].id, station_id="station-b", tube_c=12.0, elevation_deg=30.0,
        filter_index=0, best_focus_steps=2200.0, observed=1,
    )
    with pytest.raises(ValueError, match="Scan IDs must be unique"):
        merge_epoch(epoch(
            "tour-7",
            [station("station-a", "batch-a", a, online=True),
             station("station-b", "batch-b", b + [colliding], online=True)],
        ))


def test_parameters_locked_identically_across_handoff_and_merge():
    a, b = _two_station_library()
    pending = [scan("station-a", 750, -12.0, 25.0, 0, 0.0, observed=0)]
    online_scans = a + pending
    b_range = ConditionRange(
        tube_c=(min(s.tube_c for s in b), max(s.tube_c for s in b)),
        elevation_deg=(min(s.elevation_deg for s in b), max(s.elevation_deg for s in b)),
        filter_index=(0, 0),
    )
    plan = plan_handoff(epoch(
        "tour-8",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", [], online=False, condition_range=b_range)],
        neighbors=7,
    ))
    full_epoch = epoch(
        "tour-8",
        [station("station-a", "batch-a", online_scans, online=True),
         station("station-b", "batch-b", b, online=True)],
        neighbors=7,
    )
    recovered = recover_epoch(full_epoch, plan)
    assert plan["parameters"] == {"neighbors": 7}
    assert recovered["parameters"] == {"neighbors": 7}
    assert recovered["all_consistent"] is True
    for item in plan["handoff"]:
        assert len(item["neighbors"]) == 7
