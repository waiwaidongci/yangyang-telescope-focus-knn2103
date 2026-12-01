"""合库与断网交接共用的距离加权近邻估计。

两处都调用本模块，因此交接刻度（focus_steps / preset_step）与复扫判定（review）
与“原批次合并”的合库结果天然同口径。刻度采用 :mod:`src.domain.algorithm` 的同一组
STEP_SCALES，近邻数来自锁定的参数，距离为各轴除以刻度后的欧氏距离。

为让两套计算逐位一致，所有次序都确定化：距离相同按来源库内的稳定次序破平，
浮点输出统一经 :func:`src.domain.numeric.number` 收敛到 6 位小数。
"""
from dataclasses import dataclass

import numpy as np

from src.domain.algorithm import SPREAD_LIMIT, STEP_SCALES, SUPPORT_LIMIT
from src.domain.federation.contract import SENSOR_FIELDS
from src.domain.numeric import matrix, number


@dataclass(frozen=True)
class NeighborEvidence:
    """一个被采用近邻的可回读来源。"""

    scan_id: str
    station_id: str
    distance: float
    focus_steps: float


@dataclass(frozen=True)
class Estimate:
    scan_id: str
    station_id: str
    focus_steps: float
    preset_step: int
    nearest_scan_id: str
    furthest_neighbor_distance: float
    neighbor_spread_steps: float
    review: bool
    neighbors: tuple[NeighborEvidence, ...]


def _as_dict(row):
    return row if isinstance(row, dict) else row.model_dump()


def _scaled(rows):
    return matrix(rows, SENSOR_FIELDS) / np.asarray(STEP_SCALES, dtype=float)


def _nearest(reference_points, target_point, k):
    """返回 k 个近邻的 (参考行号, 距离)，按距离升序、行号升序确定破平。"""
    distances = np.linalg.norm(reference_points - target_point, axis=1)
    order = np.lexsort((np.arange(len(distances)), distances))[:k]
    return [(int(index), float(distances[index])) for index in order]


def estimate_targets(reference_rows, target_rows, k):
    """用参考库对每个待估星位做距离加权近邻回归。

    reference_rows / target_rows 均为带 SENSOR_FIELDS、best_focus_steps、id、station_id 的字典。
    参考库不足 k 个时抛 ValueError，由调用方决定是整批拒绝还是延后。
    """
    if len(reference_rows) < k:
        raise ValueError(
            f"Not enough real scans for {k} neighbors (have {len(reference_rows)})."
        )
    reference_rows = [_as_dict(row) for row in reference_rows]
    target_rows = [_as_dict(row) for row in target_rows]
    ref_points = _scaled(reference_rows)
    ref_focus = np.asarray([row["best_focus_steps"] for row in reference_rows], dtype=float)
    target_points = _scaled(target_rows)

    estimates = []
    for target, point in zip(target_rows, target_points):
        picked = _nearest(ref_points, point, k)
        distances = np.asarray([distance for _, distance in picked], dtype=float)
        positions = [index for index, _ in picked]
        values = ref_focus[positions]

        # 与 sklearn KNeighborsRegressor(weights="distance") 同口径：权重=1/距离，
        # 距离为 0（与某参考点重合）时直接取该点，避免除零。
        if np.any(distances == 0.0):
            estimate_value = float(values[np.argmin(distances)])
            weights = None
        else:
            weights = 1.0 / distances
            estimate_value = float(np.dot(weights, values) / weights.sum())

        spread = float(np.ptp(values))
        furthest = float(distances[-1])
        review = bool(furthest > SUPPORT_LIMIT or spread > SPREAD_LIMIT)
        evidence = tuple(
            NeighborEvidence(
                scan_id=reference_rows[index]["id"],
                station_id=reference_rows[index]["station_id"],
                distance=number(distance),
                focus_steps=number(float(ref_focus[index])),
            )
            for index, distance in picked
        )
        estimates.append(
            Estimate(
                scan_id=target["id"],
                station_id=target["station_id"],
                focus_steps=number(estimate_value),
                preset_step=int(np.rint(estimate_value)),
                nearest_scan_id=reference_rows[picked[0][0]]["id"],
                furthest_neighbor_distance=number(furthest),
                neighbor_spread_steps=number(spread),
                review=review,
                neighbors=evidence,
            )
        )
    return estimates


def record_dict(estimate: Estimate):
    """与单站 algorithm.evaluate 输出列保持一致的交付行。"""
    return {
        "id": estimate.scan_id,
        "focus_steps": estimate.focus_steps,
        "preset_step": estimate.preset_step,
        "nearest_scan_id": estimate.nearest_scan_id,
        "furthest_neighbor_distance": estimate.furthest_neighbor_distance,
        "neighbor_spread_steps": estimate.neighbor_spread_steps,
        "review": estimate.review,
    }
