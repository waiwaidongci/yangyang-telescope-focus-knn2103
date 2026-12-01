"""Handoff criterion for 流动天文台望远镜对焦."""


RULE = {"metric": 'focus_holdout_mae', "operator": '<=', "threshold": 24,
        "success_action": 'preset_field_scope_focus', "fallback_action": 'repeat_reference_star_sweep'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
