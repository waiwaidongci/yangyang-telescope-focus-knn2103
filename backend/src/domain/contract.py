"""Input contract for 流动天文台望远镜对焦."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-telescope-focus-knn'
TITLE = '流动天文台望远镜对焦'
METHOD = '距离加权近邻回归'
TEAM = '洄星科普车两人观测组'
WORKFLOW = '每站架好三脚架后先在不同镜筒温度、仰角和滤镜下做参考星扫描。按上一站刻度易跑焦，全量扫描又挤占观众时段，车队需要知道哪些测况已有邻近历史。'
DOWNSTREAM = '向开场值班员交接初始对焦刻度、参考星扫描误差和必须完整扫焦的测况。'
RESOURCE = 'reference-star-scans'
SAMPLE_FILE = 'field-scopes-focus-31.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'focus_steps'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    tube_c: float = Field(ge=-20, le=40)
    elevation_deg: float = Field(ge=10, le=89)
    filter_index: int = Field(ge=0, le=2)
    best_focus_steps: float = Field(ge=0, le=6000)
    observed: int = Field(ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    neighbors: int = Field(5, ge=3, le=14)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
