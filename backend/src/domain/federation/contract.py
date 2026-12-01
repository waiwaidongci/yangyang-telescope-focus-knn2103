"""输入契约：巡展各站的参考星扫描与测况范围。

扫描记录只在本站批次内出现；测况范围（condition range）是缺站时唯一允许外带的信息，
它描述该站已锁定批次中实扫测况的轴对齐包围盒，用于证明缺站数据是否可能改变近邻集合。
"""
from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import Observation
from src.domain.numeric import number


# 与单站算法共用的测距坐标轴与“一个测况步”的刻度，保证测距办法一致。
SENSOR_FIELDS = ("tube_c", "elevation_deg", "filter_index")
# 交接时每个星位需要回读的测况字段。
CONDITION_FIELDS = SENSOR_FIELDS


class FederatedParameters(BaseModel):
    """合库计算与断网交接必须使用同一份近邻数与测距刻度。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    neighbors: int = Field(5, ge=3, le=14)


class StationScan(Observation):
    """一条实扫参考星。沿用单站观测契约，另需标记其来源站。"""

    station_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")


class ConditionRange(BaseModel):
    """某站已锁定批次实扫测况的轴对齐范围（含端点）。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    tube_c: tuple[float, float]
    elevation_deg: tuple[float, float]
    filter_index: tuple[float, float]

    def bounds(self):
        ranges = (self.tube_c, self.elevation_deg, self.filter_index)
        for low, high in ranges:
            if low > high:
                raise ValueError("Condition range lower bound must not exceed its upper bound.")
        return tuple((float(low), float(high)) for low, high in ranges)


class StationInput(BaseModel):
    """开算时锁定的一个站：批次、测况范围、在线状态与本站实扫。

    缺站只允许提供 ``condition_range`` 与批次/校验信息，``scans`` 必须为空，
    因为原始扫描留在各站、断网时无法外带。
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    station_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    batch_id: str = Field(min_length=1, max_length=80)
    batch_sha256: str = Field(min_length=12, max_length=128)
    online: bool
    condition_range: ConditionRange
    scans: list[StationScan] = Field(default_factory=list, max_length=5000)


class EpochInput(BaseModel):
    """一次开算锁定的全车队批次与测况范围快照。"""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    tour_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._-]+$")
    epoch: int = Field(ge=1, le=100_000)
    parameters: FederatedParameters = FederatedParameters()
    stations: list[StationInput] = Field(min_length=1, max_length=64)


def validate_epoch(epoch: EpochInput):
    """跨站一致性检查，返回规整后的站列表，失败抛 ValueError。"""
    stations = epoch.stations
    identifiers = [station.station_id for station in stations]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Station IDs must be unique within a tour epoch.")
    batch_keys = [(station.station_id, station.batch_id) for station in stations]
    if len(set(batch_keys)) != len(batch_keys):
        raise ValueError("Each station must lock a single distinct batch for the epoch.")

    seen_scan_ids: set[str] = set()
    for station in stations:
        for scan in station.scans:
            if scan.station_id != station.station_id:
                raise ValueError("Each scan must be attributed to the station that holds it.")
            if scan.id in seen_scan_ids:
                raise ValueError("Scan IDs must be unique across the merged library.")
            seen_scan_ids.add(scan.id)
        if not station.online and station.scans:
            raise ValueError("An offline station cannot export its raw scans; only its condition range.")
        # 在线站若给了扫描，则范围必须真正覆盖这些扫描（范围是开算时锁定的事实）。
        if station.online and station.scans:
            _assert_range_covers(station)
    return stations


def _assert_range_covers(station: StationInput):
    bounds = station.condition_range.bounds()
    for axis, (low, high) in zip(CONDITION_FIELDS, bounds):
        values = [getattr(scan, axis) for scan in station.scans]
        if min(values) < low or max(values) > high:
            raise ValueError(f"Station {station.station_id} condition range does not cover its scans on {axis}.")


def rounded_position(scan: StationScan):
    """回读星位时使用的规整测况坐标，统一走 numeric.number 保持刻度口径。"""
    return {field: number(getattr(scan, field)) for field in CONDITION_FIELDS}
