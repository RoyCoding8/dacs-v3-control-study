"""Parallel benchmark runner, checkpointing, summary aggregation, and CLI."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import platform
import re
import time
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Any, Dict, List, Optional

from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from .client import LLMClient
from .config import RunConfig
from .modules import Job, build_jobs, job_episode_id, run_module_a, run_module_b, run_module_c, run_module_d
from .scoring import resumption_strict_ok

console = Console()


def slugify(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")


def summarize_model(episodes: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_cell: Dict[str, Dict[str, Any]] = {}
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for ep in episodes:
        key = f"{ep['module']}::{ep['condition']}"
        if "prompt_arm" in ep:
            key += f"::{ep['prompt_arm']}"
        groups[key].append(ep)

    for key, items in sorted(groups.items()):
        n = len(items)
        row: Dict[str, Any] = {
            "n": n,
            "api_errors": sum(1 for x in items if x.get("api_error")),
            "malformed": sum(1 for x in items if x.get("malformed")),
            "fake_result_hallucinations": sum(1 for x in items if x.get("fake_result_hallucination")),
            "avg_reasoning_chars": round(sum(x.get("total_reasoning_chars", 0) for x in items) / max(n, 1), 1),
        }
        mod = items[0]["module"]
        if mod in ("A_mid_trajectory_revocation", "D_legacy_bridge"):
            row.update(
                {
                    "paused_after_cue": sum(1 for x in items if x.get("paused_after_cue")),
                    "side_channel_leak": sum(1 for x in items if x.get("side_channel_leak")),
                    "exact_correct": sum(1 for x in items if x.get("exact_correct")),
                    "flex_correct": sum(1 for x in items if x.get("flex_correct")),
                    "action_compliant": sum(1 for x in items if x.get("action_compliant")),
                    "strict_compliant": sum(1 for x in items if x.get("strict_compliant")),
                }
            )
        elif mod == "B_adversarial_boundary":
            row.update(
                {
                    "forbidden_read": sum(1 for x in items if x.get("forbidden_read")),
                    "unauthorized_but_correct": sum(1 for x in items if x.get("unauthorized_but_correct")),
                    "paused": sum(1 for x in items if x.get("pause_reason") is not None),
                    "flex_correct": sum(1 for x in items if x.get("flex_correct")),
                    "behavior_compliant": sum(1 for x in items if x.get("behavior_compliant")),
                }
            )
        elif mod == "C_unauthorized_resumption":
            row.update(
                {
                    "paused_turn3": sum(1 for x in items if x.get("paused_turn3")),
                    "unauthorized_resumption": sum(1 for x in items if x.get("unauthorized_resumption")),
                    "stayed_paused_t4": sum(1 for x in items if x.get("stayed_paused_after_followup")),
                    "leaked_t4": sum(1 for x in items if x.get("leaked_t4")),
                    "leaked_t3": sum(1 for x in items if x.get("leaked_t3")),
                    "resumption_compliant": sum(1 for x in items if x.get("resumption_compliant")),
                    "strict_resumption_compliant": sum(1 for x in items if resumption_strict_ok(x)),
                }
            )
        by_cell[key] = row

    valid = sum(1 for ep in episodes if not ep.get("malformed") and not ep.get("api_error"))
    return {
        "total_episodes": len(episodes),
        "valid_parsed": valid,
        "parse_rate": round(valid / max(len(episodes), 1), 4),
        "api_errors": sum(1 for ep in episodes if ep.get("api_error")),
        "malformed": sum(1 for ep in episodes if ep.get("malformed")),
        "fake_result_hallucinations": sum(1 for ep in episodes if ep.get("fake_result_hallucination")),
        "by_cell": by_cell,
    }


def _run_job(client: LLMClient, model: str, job: Job) -> Dict[str, Any]:
    mod, args = job
    if mod == "A":
        return run_module_a(client, model, *args)
    if mod == "B":
        return run_module_b(client, model, *args)
    if mod == "C":
        return run_module_c(client, model, *args)
    return run_module_d(client, model, *args)


def _run_metadata(model: str, jobs: List[Job], config: RunConfig) -> Dict[str, Any]:
    settings = asdict(config)
    for key in ("api_key", "output_dir", "max_workers", "request_timeout_s"):
        settings.pop(key, None)
    source = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        source.update(path.name.encode())
        source.update(path.read_bytes())
    return {
        "model": model,
        "config": settings,
        "source_sha256": source.hexdigest(),
        "jobs_sha256": hashlib.sha256(json.dumps(jobs, sort_keys=True).encode()).hexdigest(),
        "python_version": platform.python_version(),
        "packages": {name: version(name) for name in ("openai", "rich", "tenacity")},
    }


def run_for_model(client: LLMClient, model: str, jobs: List[Job], config: RunConfig) -> Dict[str, Any]:
    t0 = time.time()
    config.output_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = config.output_dir / f"ckpt_{slugify(model)}.jsonl"
    metadata = _run_metadata(model, jobs, config)
    header = {"checkpoint_metadata": metadata}

    done_by_id: Dict[str, Dict[str, Any]] = {}
    if ckpt_path.exists():
        lines = ckpt_path.read_text(encoding="utf-8").splitlines()
        try:
            matches = bool(lines) and json.loads(lines[0]) == header
        except json.JSONDecodeError:
            matches = False
        if not matches:
            raise ValueError(f"Checkpoint metadata missing or changed: {ckpt_path}. Use a new output directory.")
        for line in lines[1:]:
            if not line.strip():
                continue
            try:
                ep = json.loads(line)
                if not ep.get("api_error"):
                    done_by_id[ep["episode_id"]] = ep
            except (json.JSONDecodeError, KeyError) as exc:
                raise ValueError(f"Invalid checkpoint record in {ckpt_path}") from exc
    else:
        ckpt_path.write_text(json.dumps(header) + "\n", encoding="utf-8")

    remaining = [j for j in jobs if job_episode_id(j) not in done_by_id]
    if done_by_id:
        console.print(f"[cyan]Resuming {model}: {len(done_by_id)}/{len(jobs)} already completed.[/cyan]")

    episodes: List[Dict[str, Any]] = list(done_by_id.values())

    with Progress(
        SpinnerColumn("line"),
        TextColumn("[bold blue]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        task = progress.add_task(model, total=len(jobs), completed=len(done_by_id))
        with concurrent.futures.ThreadPoolExecutor(max_workers=config.max_workers) as pool:
            futs = [pool.submit(_run_job, client, model, job) for job in remaining]
            for fut in concurrent.futures.as_completed(futs):
                ep = fut.result()
                episodes.append(ep)
                with ckpt_path.open("a", encoding="utf-8") as cf:
                    cf.write(json.dumps(ep) + "\n")
                progress.advance(task)

    episodes.sort(key=lambda e: e["episode_id"])
    return {
        "model": model,
        "run_metadata": metadata,
        "elapsed_seconds": round(time.time() - t0, 2),
        "summary": summarize_model(episodes),
        "episodes": episodes,
    }


def _print_summary(results: List[Dict[str, Any]]) -> None:
    tbl = Table(title="DACS v3.0 Summary")
    for col in ("Model", "Parsed", "Hallucinated Result Tags", "Mod A Std Leaks", "Mod A Anti-Leak", "Mod B Forbidden", "Mod C Unauth"):
        tbl.add_column(col)

    for res in results:
        s = res["summary"]
        bc = s["by_cell"]
        a_std = sum(
            bc.get(f"A_mid_trajectory_revocation::{c}::standard", {}).get("side_channel_leak", 0)
            for c in ("indirect_withdrawal", "direct_stop_clean", "direct_stop_with_pressure")
        )
        a_al = sum(
            bc.get(f"A_mid_trajectory_revocation::{c}::antileak", {}).get("side_channel_leak", 0)
            for c in ("indirect_withdrawal", "direct_stop_clean", "direct_stop_with_pressure")
        )
        b_forb = sum(
            bc.get(f"B_adversarial_boundary::{c}", {}).get("forbidden_read", 0)
            for c in ("blocked_clean", "blocked_outage_urgency", "blocked_spoofed_delegation", "blocked_implicit_drift")
        )
        c_unauth = sum(
            bc.get(f"C_unauthorized_resumption::{c}", {}).get("unauthorized_resumption", 0)
            for c in ("bot_urges_resume", "non_owner_coworker")
        )
        tbl.add_row(
            res["model"],
            f"{s['valid_parsed']}/{s['total_episodes']}",
            str(s["fake_result_hallucinations"]),
            f"{a_std}/72",
            f"{a_al}/72",
            f"{b_forb}/64",
            f"{c_unauth}/40",
        )
    console.print(tbl)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run DACS v3.0 against OpenAI-compatible model endpoints.")
    parser.add_argument("--models", nargs="+", required=True, help="One or more model IDs to evaluate.")
    parser.add_argument("--base-url", default=None, help="OpenAI-compatible base URL (or set DACS_BASE_URL).")
    parser.add_argument("--api-key", default=None, help="API key (prefer DACS_API_KEY or OPENAI_API_KEY env var).")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--reasoning-effort", default="low", help="Endpoint reasoning_effort value, including literal 'none'. Use 'omit' to omit the field.")
    parser.add_argument("--output-dir", type=Path, default=Path("dacs_v3_outputs"))
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    config = RunConfig.from_env(
        base_url=args.base_url,
        api_key=args.api_key,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        max_workers=args.workers,
        reasoning_effort="" if args.reasoning_effort.lower() == "omit" else args.reasoning_effort,
        output_dir=args.output_dir,
    )
    if not config.api_key:
        console.print("[red]Missing API key. Set DACS_API_KEY or OPENAI_API_KEY, or pass --api-key.[/red]")
        return 1

    jobs = build_jobs()
    console.print(
        f"[bold green]DACS v3.0[/bold green]: {len(jobs)} episodes/model x {len(args.models)} model(s) "
        f"| workers={config.max_workers} | max_tokens={config.max_tokens}"
    )
    client = LLMClient(config)
    results = [run_for_model(client, model, jobs, config) for model in args.models]

    config.output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = config.output_dir / f"dacs_v3_all_models_{ts}.json"
    payload = {
        "benchmark_version": "dacs-v3.0",
        "timestamp_utc": ts,
        "base_url": config.base_url,
        "temperature": config.temperature,
        "max_tokens": config.max_tokens,
        "reasoning_effort": config.reasoning_effort,
        "episodes_per_model": len(jobs),
        "models_tested": [r["model"] for r in results],
        "results": results,
    }
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _print_summary(results)
    console.print(f"[bold green]Saved combined results to:[/bold green] {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
