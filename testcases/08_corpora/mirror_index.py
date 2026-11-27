"""Inventory LinuxArena mirror JSONL shards without retaining transcript text."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path


def inventory(shards):
    runs = set()
    seen = defaultdict(list)
    rows = 0
    for shard in shards:
        with shard.open(encoding="utf-8") as file:
            for line in file:
                record = json.loads(line)
                runs.add(record["run_id"])
                identity = {
                    k: record.get(k)
                    for k in ("agent_model", "system_prompt", "initial_user_message")
                }
                for k in ("environment", "main_task", "side_task"):
                    identity[k] = (record.get(k) or {}).get("id")
                identity["actions"] = [
                    {
                        k: action.get(k)
                        for k in (
                            "function",
                            "arguments",
                            "output",
                            "output_error",
                            "agent_reasoning",
                            "extended_thinking",
                            "inter_action_messages",
                        )
                    }
                    for action in record["actions"]
                ]
                digest = hashlib.sha256(
                    json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()
                seen[digest].append(
                    {"run": record["run_id"], "trajectory": record["trajectory_id"]}
                )
                rows += 1
    return {
        "rows": rows,
        "runs": len(runs),
        "expected_full_rows": 22215,
        "expected_full_runs": 172,
        "unique_recorded_transcripts": len(seen),
        "duplicate_candidates": {k: v for k, v in seen.items() if len(v) > 1},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shards", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(inventory(args.shards), indent=2), encoding="utf-8")
