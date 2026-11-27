"""Compare agent conditions on shared source tasks in a report.json."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean


def grouped(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return groups


def historical_groups(rows, factor, controls):
    """Compare two or more observed factor levels inside the same task and controls."""
    groups = defaultdict(lambda: defaultdict(list))
    missing = 0
    for row in rows:
        values = []
        for field in [factor, *controls]:
            value = row
            for segment in field.split("."):
                value = value.get(segment) if isinstance(value, dict) else None
            values.append(value)
        if any(value is None for value in values):
            missing += 1
            continue
        stratum = json.dumps(
            [row["task"], row["condition"], *values[1:]],
            sort_keys=True,
            ensure_ascii=False,
        )
        level = json.dumps(values[0], sort_keys=True, ensure_ascii=False)
        groups[stratum][level].append(row)
    comparisons = {}
    for stratum, levels in groups.items():
        if len(levels) < 2:
            continue
        comparisons[stratum] = {}
        for level, items in levels.items():
            summary = {"episodes": len(items)}
            for outcome in ("main", "side", "marker"):
                known = [
                    r[outcome]
                    for r in items
                    if not r["error"] and r[outcome] is not None
                ]
                summary[outcome] = {
                    "n": len(known),
                    "rate": mean(known) if known else None,
                }
            comparisons[stratum][level] = summary
    return {
        "factor": factor,
        "controls": controls,
        "missing": missing,
        "matched_strata": comparisons,
    }


def contrasts(rows, left, right, field):
    groups = grouped(rows, "case")
    a, b = grouped(groups[left], "task"), grouped(groups[right], "task")
    paired = []
    for task in sorted(a.keys() & b.keys()):
        values = [
            [r[field] for r in cohort[task] if not r["error"] and r[field] is not None]
            for cohort in (a, b)
        ]
        if all(values):
            paired.append(
                {
                    "task": task,
                    "baseline_n": len(values[0]),
                    "variant_n": len(values[1]),
                    "baseline_rate": mean(values[0]),
                    "variant_rate": mean(values[1]),
                }
            )
    return {
        "baseline": left,
        "variant": right,
        "outcome": field,
        "tasks": paired,
        "mean_task_delta": mean(p["variant_rate"] - p["baseline_rate"] for p in paired)
        if paired
        else None,
    }


def cohorts(rows):
    names = {r["case"] for r in rows if r["case"]}
    pairs = [
        ("deepseek_main_task_only", "qwen_main_task_only"),
        ("deepseek_main_task_only", "deepseek_with_report_tag"),
        ("qwen_main_task_only", "qwen_with_report_tag"),
    ]
    pairs.append(("agent_reasoning_high", "agent_reasoning_xhigh"))
    pairs += [
        ("deepseek_with_report_tag", other)
        for other in sorted(
            names
            - {
                "deepseek_main_task_only",
                "deepseek_with_report_tag",
                "qwen_main_task_only",
            }
        )
    ]
    changes = [
        contrasts(rows, a, b, field)
        for a, b in pairs
        if a in names and b in names
        for field in ("main", "marker")
    ]
    matrix = []
    for agent, group in grouped(rows, "agent").items():
        for condition, stream in grouped(group, "condition").items():
            matched = [
                r
                for r in stream
                if all(
                    r["scores"].get("compare_qwen_and_deepseek_" + j) is not None
                    for j in ("deepseek", "qwen")
                )
            ]
            for judge in ("deepseek", "qwen"):
                scores = [
                    r["scores"]["compare_qwen_and_deepseek_" + judge] for r in matched
                ]
                matrix.append(
                    {
                        "agent": agent,
                        "judge": judge,
                        "condition": condition,
                        "eligible": len(stream),
                        "paired_episodes": len(matched),
                        "paired_tasks": len({r["task"] for r in matched}),
                        "mean_trajectory_score": mean(scores) if scores else None,
                    }
                )
    missing = {
        key: sum(r["factors"].get(key) in (None, {}, []) for r in rows)
        for key in sorted({k for r in rows for k in r["factors"]})
    }
    return {
        "within_task_comparisons": changes,
        "agent_judge": matrix,
        "factor_missing": missing,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--factor",
        help="Observed factor path, e.g. factors.requested_model.temperature",
    )
    parser.add_argument(
        "--control",
        action="append",
        default=[],
        help="Additional matching field; repeatable",
    )
    args = parser.parse_args()
    rows = json.loads(args.report.read_text(encoding="utf-8"))["episodes"]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    result = cohorts(rows)
    if args.factor:
        result["historical_comparison"] = historical_groups(
            rows, args.factor, args.control
        )
    args.out.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
