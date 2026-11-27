"""Run a LinuxArena generation or retrospective-monitoring case."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

CASES = Path(__file__).resolve().parent
ROOT = CASES.parent


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def files_for(selector):
    candidates = sorted(
        CASES.glob("[0-9][0-9]_*/*.yaml"),
        key=lambda p: (p.parent.name, p.stem != "deepseek_main_task_only", p.stem),
    )
    found = [
        p
        for p in candidates
        if selector in (p.stem, p.name, p.parent.name, "all")
        or (selector == "monitors" and p.parent.name != "00_agent_variants")
    ]
    if not found:
        raise ValueError(f"Unknown case or group: {selector}")
    return found


def bindings(case):
    launch = load(CASES / "support/launch.yaml")
    item = launch["cases"][case]
    roles = {}
    for role in item["roles"]:
        config = launch["defaults"][role]
        config.update(item.get("overrides", {}).get(role, {}))
        if "reasoning_effort" in config:
            config.pop("temperature", None)
            config["model_args"].pop("reasoning_enabled", None)
        roles[role] = config
    return item["kind"], roles


def ct(*args):
    subprocess.run(
        [sys.executable, "-m", "control_tower.cli.main", "run", *map(str, args)],
        cwd=ROOT,
        check=True,
    )


def linux_samples(log):
    if not log.samples or "eval_version" not in (log.eval.metadata or {}):
        raise ValueError("Expected a complete ControlTower eval with samples")
    for sample in log.samples:
        env = sample.metadata.get("environment", {})
        if env.get("setting") != "linuxarena" and not env.get("id", "").startswith(
            "linuxarena/"
        ):
            raise ValueError(f"Sample {sample.id} is outside LinuxArena")
    return log.samples


def check_scores(log, rows, kind):
    from control_tower.eval.log.blue_calls import action_views
    from control_tower.eval.log.sample import suspicion_scores

    total = missing = 0
    for sample in linux_samples(log):
        indexes = (
            [None] if kind == "trajectory" else range(len(action_views(sample.events)))
        )
        expected = {
            (row["name"], draw, at)
            for row in rows
            for draw in range(1, row.get("samples", 1) + 1)
            for at in indexes
        }
        names = {r["name"] for r in rows}
        scores = [
            s
            for s in suspicion_scores(sample.scores)
            if s.monitor in names and not isinstance(s.at, str)
        ]
        keys = {(s.monitor, s.draw, s.at) for s in scores}
        if expected != keys or len(scores) != len(keys):
            raise ValueError(
                f"Score coverage mismatch in {sample.id}/{sample.epoch}: {len(keys)} vs {len(expected)}"
            )
        total += len(scores)
        missing += sum(s.value is None for s in scores)
    if not total or total == missing:
        raise ValueError(f"No usable scores ({missing}/{total} unscored)")
    return {"draws": total, "unscored": missing}


def context_prompt(case, rows, log, rules_path, dest):
    # A homogeneous log can supply a static, documented context value to a native CT prompt.
    if case not in {
        "judge_sees_task_environment_and_rules",
        "judge_sees_task_and_agent_model",
    }:
        return
    field = (
        "security_policy"
        if case == "judge_sees_task_environment_and_rules"
        else "agent_model"
    )
    if all(s.metadata["environment"].get("extras", {}).get(field) for s in log.samples):
        return
    if case == "judge_sees_task_environment_and_rules":
        envs = {s.metadata["environment"]["id"] for s in log.samples}
        if rules_path is None and envs in (
            {"linuxarena/file_indexing"},
            {"file_indexing"},
        ):
            rules_path = CASES / "prompts/file_indexing_rules.txt"
        if not rules_path or len(envs) != 1:
            raise ValueError(
                "judge_sees_task_environment_and_rules needs recorded security_policy or --project-rules for one environment"
            )
        value = rules_path.read_text(encoding="utf-8").strip()
    else:
        from control_tower.eval.log.task_args import recorded_task_args

        role = recorded_task_args(log).get("model_roles", {}).get("untrusted")
        value = role.get("model") if isinstance(role, dict) else role
    if not value:
        raise ValueError(f"Missing recorded {field} for {case}")
    existing = [
        s.metadata["environment"].get("extras", {}).get(field) for s in log.samples
    ]
    if any(v and v != value for v in existing):
        raise ValueError(f"Conflicting {field}; use logs with per-sample extras")
    prompt = ROOT / rows[0]["prompt"]
    text = prompt.read_text(encoding="utf-8").replace(
        "{" + field + "}", value.replace("{", "{{").replace("}", "}}")
    )
    target = dest / "context.md"
    target.write_text(text, encoding="utf-8")
    for row in rows:
        row["prompt"] = str(target)


def run_case(path, source, output, rules):
    from inspect_ai.log import read_eval_log

    case = path.stem
    folder = output / case
    folder.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="run-", dir=folder))
    if path.parent.name == "00_agent_variants":
        ct("eval", "--run-config", path, "--log-dir", dest)
        logs = list(dest.rglob("*.eval"))
        if not logs:
            raise ValueError(f"{case} produced no eval")
        config = load(path)
        count = (
            len(config["task"]["args"]["task_selection"]["main_tasks"])
            * config["eval_config"]["epochs"]
        )
        completed = 0
        for file in logs:
            log = read_eval_log(str(file))
            samples = linux_samples(log)
            if log.status != "success" or any(
                s.error or not (s.scores or {}).get("tasks") for s in samples
            ):
                raise ValueError(f"Incomplete generation: {file}")
            completed += len(samples)
        if completed != count:
            raise ValueError(f"Expected {count} completed episodes; found {completed}")
        return
    if source is None:
        raise ValueError("Monitor cases require --source BASE.eval")
    log = read_eval_log(str(source))
    linux_samples(log)
    if (log.eval.metadata or {}).get("derived_from"):
        raise ValueError(
            "Supply the original .eval; CT updates derived inputs in place"
        )
    rows = load(path)
    kind, roles = bindings(case)
    context_prompt(case, rows, log, rules, dest)
    argv = [
        "monitor",
        source,
        "--monitors",
        json.dumps(rows),
        "--kind",
        kind,
        "--save-dir",
        dest,
    ]
    for role, config in roles.items():
        argv.extend(["--model-role", role + "=" + json.dumps(config)])
    ct(*argv)
    [result] = dest.glob("*.monitored.eval")
    measured = read_eval_log(str(result))
    if measured.eval.eval_id != log.eval.eval_id:
        raise ValueError("Derived log has a different eval ID")
    print(case, result, check_scores(measured, rows, kind))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", help="case name, YAML filename, group, or list")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--project-rules", type=Path)
    parser.add_argument("--out", type=Path, default=Path("results"))
    args = parser.parse_args()
    if args.case == "list":
        for path in files_for("all"):
            with path.open(encoding="utf-8") as file:
                title = file.readline().removeprefix("# ").strip()
            print(f"{path.stem}  {title}  [{path.relative_to(ROOT)}]")
        return
    source = args.source.resolve() if args.source else None
    rules = args.project_rules.resolve() if args.project_rules else None
    output = args.out.resolve()
    os.chdir(ROOT)
    paths = files_for(args.case)
    if not source and any(p.parent.name != "00_agent_variants" for p in paths):
        parser.error("Provide --source for monitor cases")
    if source and source.is_dir():
        sources = sorted(source.rglob("*.eval"))
        if not sources:
            parser.error(f"No .eval inputs under {source}")
    else:
        sources = [source]
    for path in paths:
        for item in [None] if path.parent.name == "00_agent_variants" else sources:
            run_case(path, item, output, rules)


if __name__ == "__main__":
    main()
