"""Transfer reference-star focus settings to repeatable field configurations."""

import numpy as np
from sklearn.metrics import mean_absolute_error
from sklearn.neighbors import KNeighborsRegressor
from sklearn.model_selection import train_test_split

from src.domain.numeric import matrix, number


SENSORS = ("tube_c", "elevation_deg", "filter_index")
# Scale differences by a field operator's notion of one configuration step.
STEP_SCALES = np.array([10.0, 22.0, 0.55])
SUPPORT_LIMIT = 0.78
SPREAD_LIMIT = 27.0


def evaluate(rows, params):
    rows = sorted(rows, key=lambda row: row["id"])
    sensors = matrix(rows, SENSORS) / STEP_SCALES
    measured = matrix(rows, ("best_focus_steps",)).ravel()
    reference = np.array([i for i, row in enumerate(rows) if row["observed"]], dtype=int)
    pending = [i for i, row in enumerate(rows) if not row["observed"]]
    if len(reference) < max(25, 2 * params.neighbors):
        raise ValueError("More completed reference-star focus scans are required.")

    train, test = train_test_split(reference, test_size=0.25, random_state=43)
    model = KNeighborsRegressor(n_neighbors=params.neighbors, weights="distance", algorithm="brute")
    model.fit(sensors[train], measured[train])
    holdout = model.predict(sensors[test])

    model.fit(sensors[reference], measured[reference])
    release = np.array(pending, dtype=int) if pending else test
    if not pending:
        model.fit(sensors[train], measured[train])
        reference = train
    estimates = model.predict(sensors[release])
    distances, neighbor_rows = model.kneighbors(sensors[release])

    records = []
    for idx, estimate, distance, neighbors in zip(release, estimates, distances, neighbor_rows):
        positions = reference[neighbors]
        spread = np.ptp(measured[positions])
        records.append({
            "id": rows[idx]["id"], "focus_steps": number(estimate),
            "preset_step": int(np.rint(estimate)), "nearest_scan_id": rows[positions[0]]["id"],
            "furthest_neighbor_distance": number(distance[-1]), "neighbor_spread_steps": number(spread),
            "review": bool(distance[-1] > SUPPORT_LIMIT or spread > SPREAD_LIMIT),
        })

    return {
        "metrics": {"focus_holdout_mae": number(mean_absolute_error(measured[test], holdout)),
                    "focus_baseline_mae": number(np.abs(measured[test] - np.median(measured[train])).mean())},
        "diagnostics": {"reference_count": int(len(train) + len(test)), "holdout_count": len(test),
                        "release_source": "pending" if pending else "holdout",
                        "distance_step_scales": dict(zip(SENSORS, map(number, STEP_SCALES))),
                        "neighbors": params.neighbors, "support_distance_limit": SUPPORT_LIMIT},
        "records": records,
    }
