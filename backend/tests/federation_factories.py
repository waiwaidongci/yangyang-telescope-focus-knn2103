"""构造巡展多站测试数据的工厂。"""
from src.domain.federation.contract import (
    ConditionRange,
    EpochInput,
    FederatedParameters,
    StationInput,
    StationScan,
)


def scan(station, seq, tube, elevation, filter_index, focus, observed=1):
    return StationScan(
        id=f"{station}-s{seq:03d}",
        station_id=station,
        tube_c=float(tube),
        elevation_deg=float(elevation),
        filter_index=int(filter_index),
        best_focus_steps=float(focus if observed else 0.0),
        observed=int(observed),
    )


def make_range(scans):
    if not scans:
        # 缺站没有可外带扫描时给一个显式范围（由调用方覆盖更真实）。
        raise ValueError("Provide an explicit condition range for a station without scans.")
    return ConditionRange(
        tube_c=(min(s.tube_c for s in scans), max(s.tube_c for s in scans)),
        elevation_deg=(min(s.elevation_deg for s in scans), max(s.elevation_deg for s in scans)),
        filter_index=(min(s.filter_index for s in scans), max(s.filter_index for s in scans)),
    )


def station(station_id, batch, scans, online, condition_range=None, sha256=None):
    return StationInput(
        station_id=station_id,
        batch_id=batch,
        batch_sha256=sha256 or f"sha256-{station_id}-{batch}",
        online=online,
        condition_range=condition_range or make_range(scans),
        scans=[] if not online else scans,
    )


def epoch(tour_id, stations, neighbors=5, seq=1):
    return EpochInput(
        tour_id=tour_id,
        epoch=seq,
        parameters=FederatedParameters(neighbors=neighbors),
        stations=stations,
    )


def grid_scans(station_id, temps, elevations, focus_fn, observed=1, filter_index=0):
    scans = []
    seq = 0
    for temp in temps:
        for elevation in elevations:
            seq += 1
            scans.append(
                scan(station_id, seq, temp, elevation, filter_index,
                     focus_fn(temp, elevation, filter_index), observed)
            )
    return scans
