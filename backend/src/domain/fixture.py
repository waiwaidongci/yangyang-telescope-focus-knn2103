"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    temperature = rng.uniform(-4, 26)
    elevation = rng.uniform(22, 83)
    filter_index = int(rng.integers(0, 3))
    focus = 2110 + 5 * temperature + 1.4 * elevation + 37 * filter_index + 13 * np.sin(elevation / 14)
    focus += rng.normal(0, 3)
    observed = int(i % 6 != 0)
    if not observed and i % 24 == 0:
        temperature += 10
    return {"tube_c": temperature, "elevation_deg": elevation, "filter_index": filter_index,
            "best_focus_steps": focus if observed else 0.0, "observed": observed}


def sample_rows():
    rng = np.random.default_rng(758)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"telescope--{i + 1:03d}", **values})
    return rows
