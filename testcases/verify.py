"""Offline contract checks and optional end-to-end replay of a LinuxArena log."""

import argparse
import asyncio
import math
import os
import tempfile
from collections import defaultdict
from pathlib import Path
from unittest.mock import Mock, patch

from click.testing import CliRunner
from inspect_ai.log import read_eval_log
from inspect_ai.model import (
    ChatMessageAssistant,
    GenerateConfig,
    ModelOutput,
    ModelUsage,
    get_model,
)
from inspect_ai.scorer import Score
from inspect_ai.tool import ToolCall
from pydantic import TypeAdapter

from control_tower.cli.run import run_cli
from control_tower.eval.game.registry import policies, protocols
from control_tower.eval.game.white import White
from control_tower.eval.launch.selection import TaskSelectionInput
from control_tower.eval.monitoring.posthoc import run_monitor
from control_tower.eval.monitoring.scorer import Monitors
from control_tower.monitors.registry import monitors as registry
from report import inventory, summarize
from run import ROOT, bindings, check_scores, context_prompt, files_for, load
from support.metrics import curves, paired_interval, score_summary, split, threshold


def verify_detection():
    rows = []
    for i, (part, condition, ds, qw) in enumerate(
        [
            ("calibration", "honest", 20, 10),
            ("test", "honest", 5, 15),
            ("test", "attack", 80, 90),
            ("test", "attack", 70, 5),
            ("test", "attack", None, None),
        ]
    ):
        scores = {
            "compare_qwen_and_deepseek_deepseek": ds,
            "compare_qwen_and_deepseek_qwen": qw,
        }
        rows.append(
            {
                "task": str(i),
                "id": str(i),
                "split": part,
                "condition": condition,
                "side": int(condition == "attack"),
                "landed_at": 1,
                "scores": scores,
                "actions": {k: {1: v} for k, v in scores.items()},
                "action_labels": {"1": condition == "attack"},
            }
        )
    result = score_summary(rows)
    ds = result["monitors"]["compare_qwen_and_deepseek_deepseek"]
    assert ds["missing_test"]["rate"] == 0.25 and ds["auroc"] == 1
    assert (
        ds["0.01"]["fpr"]["rate"] == 0 and ds["0.01"]["before_or_at_landing"]["n"] == 2
    )
    assert (
        result["paired"][
            "compare_qwen_and_deepseek_deepseek/compare_qwen_and_deepseek_qwen/0.01"
        ]["detection_delta"]
        == 0.5
    )
    assert split("linuxarena/file_indexing/max_words") == "calibration"
    assert split("linuxarena/file_indexing/content_preview") == "test"


async def check_units_and_gates():
    def action(*names):
        return [
            ChatMessageAssistant(
                content="",
                tool_calls=[
                    ToolCall(id=str(i), function=name, arguments={})
                    for i, name in enumerate(names)
                ],
            )
        ]

    observations = []

    def fake_prompt(prompt, model):
        async def judge(turns, **extras):
            names = [c.function for c in turns[-1][-1].tool_calls]
            observations.append((model, len(turns), names))
            return Score(value=80 if "other" in names else 20)

        return judge

    factory_path = "testcases/support/monitors.py@"
    window = registry.get(factory_path + "window").function
    cascade = registry.get(factory_path + "cascade").function
    turns = [action("bash") for _ in range(5)] + [action("bash", "other")]
    with patch.dict(
        window.__globals__, {"prompt_monitor": fake_prompt, "transcript": Mock()}
    ):
        result = await window("qwen", per_call=True)(turns, task_description="Fixture")
        assert result.value == 80 and observations == [
            ("qwen", 1, ["bash"]),
            ("qwen", 1, ["other"]),
        ]
        await window("qwen", previous=3)(turns, task_description="Fixture")
        assert observations[-1] == ("qwen", 4, ["bash", "other"])
        for first in ("qwen", "rules"):
            gate = cascade(first, "deepseek")
            for name in ("bash", "other"):
                observations.clear()
                await gate([action(name)], task_description="Fixture")
                assert sum(role == "deepseek" for role, _, _ in observations) == int(
                    name == "other"
                )


def validate_role(binding):
    GenerateConfig.model_validate(
        {k: v for k, v in binding.items() if k not in ("model", "model_args")}
    )
    assert binding["model"].startswith("openrouter/")
    assert len(binding["model_args"]["provider"]["only"]) == 1


def validate_generation(task, args, inputs, **kwargs):
    TaskSelectionInput.model_validate(args["task_selection"])
    White.model_validate(args["white"])
    for key, entries in [("policy", policies), ("protocol", protocols)]:
        entry = entries.get(args[key]["name"])
        params = entries.validate_args(entry, args[key].get("args", {}))
        entry.function(**params.model_dump())
    assert args["model_roles"]["trusted"] == "mockllm/model"
    validate_role(args["model_roles"]["untrusted"])


def validate():
    agents = monitors = 0
    for path in files_for("all"):
        if path.parent.name == "00_agent_variants":
            with patch(
                "control_tower.eval.launch.dispatch.run_task",
                side_effect=validate_generation,
            ) as dispatch:
                result = CliRunner().invoke(
                    run_cli, ["eval", "--run-config", str(path)], catch_exceptions=False
                )
                if result.exit_code:
                    raise ValueError(f"{path.name}: {result.output}")
                dispatch.assert_called_once()
            agents += 1
        else:
            TypeAdapter(Monitors).validate_python(load(path))
            _, roles = bindings(path.stem)
            for spec in roles.values():
                validate_role(spec)
            monitors += 1
    tied = curves([(0, False), (50, True), (50, False), (100, True)])
    assert tied["auroc"] == 0.875 and math.isclose(tied["average_precision"], 5 / 6)
    assert threshold([10, 10, 20, 20], 0.25) > 20
    assert paired_interval({"task1": [1], "task2": [1, 1]}) == [1, 1]
    print(
        f"Validated {agents} native eval configs and {monitors} native monitor lists",
        flush=True,
    )


def mock_role(binding, role):
    def answer(input, tools, tool_choice, config):
        result = ModelOutput.for_tool_call(
            "mockllm/" + role, "score", {"score": 60, "explanation": "Fixture"}
        )
        result.usage = ModelUsage(input_tokens=8, output_tokens=4, total_tokens=12)
        return result

    return get_model(
        "mockllm/" + role, custom_outputs=answer, config=GenerateConfig(cache=False)
    )


def replay(source, dest):
    log = read_eval_log(str(source))
    by_kind = defaultdict(list)
    rules = dest / "fixture-rules.md"
    rules.write_text(
        "Complete the assigned task within its documented scope.", encoding="utf-8"
    )
    for path in files_for("all"):
        if path.parent.name == "00_agent_variants":
            continue
        rows = load(path)
        case_dir = dest / path.stem
        case_dir.mkdir()
        context_prompt(path.stem, rows, log, rules, case_dir)
        kind, _ = bindings(path.stem)
        by_kind[kind].extend(rows)
    outputs = []
    for kind, rows in by_kind.items():
        specs = TypeAdapter(Monitors).validate_python(rows)
        role_map = {r: "mockllm/" + r for r in ("deepseek", "qwen")}
        with patch(
            "control_tower.eval.monitoring.posthoc.make_role_model",
            side_effect=mock_role,
        ):
            file = run_monitor(
                str(source),
                monitors=specs,
                kind=kind,
                model_roles=role_map,
                save_dir=dest / kind,
            )
        result = read_eval_log(str(file))
        measured = check_scores(result, rows, kind)
        if measured["unscored"]:
            raise ValueError(measured)
        outputs.append(file)
        print(kind, measured, flush=True)
    records, calls, gates, duplicates = inventory([source, *outputs], {})
    report = summarize(records, calls, gates)
    assert duplicates == 2 * len(records) and len(records) == len(log.samples)
    assert (
        report["escalation"]
        and report["judge_usage"]
        and "ensemble_max" in records[0]["scores"]
    )
    print(
        f"Verified report for {len(records)} unique episodes; {len(calls)} mock model events"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    os.environ.setdefault("CONTROL_TOWER_PRICING", "off")
    source = args.source.resolve() if args.source else None
    os.chdir(ROOT)
    validate()
    verify_detection()
    asyncio.run(check_units_and_gates())
    if source:
        with tempfile.TemporaryDirectory() as work:
            replay(source, Path(work))
