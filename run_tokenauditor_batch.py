#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Run the full TokenAuditor dataset sequentially on Anvil.

Default: process all runnable records in contracts/all_contracts.csv.
The CSV contains 1,650 dataset rows: 1,649 complete artifact sets and one
explicitly skipped unresolved record.

Run from the TokenAuditor project root:
    python run_tokenauditor_batch.py --preflight-only
    python run_tokenauditor_batch.py

Resume an interrupted run:
    python run_tokenauditor_batch.py --resume-dir batch_runs/<existing_run_folder>

Optional:
    --limit 10
    --exec-limit 30 --mutation-batch 10 --max-epochs 5 --timeout 240
    --exclude-factory
    --exclude-proxy

The runner uses one Anvil instance per Oracle through the project's
helper/utils.py and runs contracts sequentially because all tasks share port
127.0.0.1:8545.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

try:
    import psutil
except ImportError:
    psutil = None


ROOT = Path(__file__).resolve().parent
DATASET_CSV = ROOT / "contracts" / "all_contracts.csv"
RESULT_DIR = ROOT / "result"
RUNS_ROOT = ROOT / "batch_runs"


def safe_name(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value or "Contract")
    return value[:80] or "Contract"


def read_dataset() -> List[Dict[str, str]]:
    if not DATASET_CSV.is_file():
        raise FileNotFoundError(
            f"Missing {DATASET_CSV}. Extract the full dataset package into the project root."
        )
    with DATASET_CSV.open("r", newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != 1650:
        raise RuntimeError(
            f"Expected 1,650 dataset rows in all_contracts.csv, found {len(rows)}."
        )
    return rows


def get_anvil_pids() -> set:
    if psutil is None:
        return set()
    pids = set()
    for proc in psutil.process_iter(["pid", "cmdline", "name"]):
        try:
            cmdline = proc.info.get("cmdline") or []
            name = (proc.info.get("name") or "").lower()
            normalized = [
                str(arg).replace("\\", "/").rsplit("/", 1)[-1].lower()
                for arg in cmdline
            ]
            if name.startswith("anvil") or any(
                arg == "anvil" or arg.startswith("anvil.exe") for arg in normalized
            ):
                pids.add(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
    return pids


def cleanup_new_anvil(before_pids: set) -> None:
    """Stop only Anvil processes created after this contract started."""
    if psutil is None:
        return
    new_pids = get_anvil_pids() - before_pids
    targets = []
    for pid in new_pids:
        try:
            proc = psutil.Process(pid)
            for child in proc.children(recursive=True):
                try:
                    child.terminate()
                    targets.append(child)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            proc.terminate()
            targets.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if targets:
        _, alive = psutil.wait_procs(targets, timeout=4)
        for proc in alive:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass


def ensure_port_free() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", 8545))
        except OSError:
            return
    raise RuntimeError(
        "127.0.0.1:8545 is occupied. Stop the manually started Ganache/Anvil process first."
    )


def validate_artifacts(rows: List[Dict[str, str]]) -> List[Dict[str, str]]:
    runnable = []
    missing = []
    for row in rows:
        if row.get("runnable") != "1":
            continue
        address = row["address"].lower()
        expected = [
            ROOT / "contracts" / "abi" / f"{address}.abi",
            ROOT / "contracts" / "creationcode" / f"{address}.bin",
            ROOT / "contracts" / "constructor" / f"{address}.txt",
        ]
        absent = [str(path) for path in expected if not path.is_file()]
        if absent:
            missing.extend(absent)
        else:
            runnable.append(row)
    if missing:
        raise RuntimeError(
            f"{len(missing)} artifact files are missing. Examples: " + "; ".join(missing[:8])
        )
    return runnable


def preflight(runnable: List[Dict[str, str]]) -> str:
    if not (ROOT / "main.py").is_file():
        raise RuntimeError("main.py not found. Run this script from TokenAuditor project root.")
    if shutil.which("anvil") is None:
        raise RuntimeError(
            "anvil.exe not found in PATH. In this PowerShell session run: "
            '$env:Path = "$env:USERPROFILE\\.foundry\\bin;$env:Path"'
        )
    if psutil is None:
        raise RuntimeError("psutil is required. Install it in the active .venv: python -m pip install psutil")

    helper_utils = ROOT / "helper" / "utils.py"
    if not helper_utils.is_file():
        raise RuntimeError(f"Missing {helper_utils}")
    helper_text = helper_utils.read_text(encoding="utf-8", errors="replace")
    if "ANVIL_HARDFORK" not in helper_text or "web3_clientVersion" not in helper_text:
        raise RuntimeError(
            "helper/utils.py must be the Anvil version with the strict client-version check."
        )

    # Confirm the real Fuzzer imports helper.utils, not the project-root legacy utils.py.
    from fuzzer import preprocess
    imported_utils = Path(preprocess.utils.__file__).resolve()
    expected_utils = helper_utils.resolve()
    if imported_utils != expected_utils:
        raise RuntimeError(
            "Wrong utils module imported by Fuzzer. "
            f"Actual: {imported_utils}; expected: {expected_utils}. "
            "Apply the Anvil import fix."
        )

    ensure_port_free()

    # Start/stop one Anvil node through the same function used by the Fuzzer.
    gp, _ = preprocess.network_prepare()
    try:
        client = preprocess.utils._rpc_call("web3_clientVersion")
        if "anvil" not in str(client).lower():
            raise RuntimeError(f"Wrong RPC client on port 8545: {client}")
    finally:
        preprocess.network_kill(gp)

    ensure_port_free()

    print("Preflight passed:")
    print(f"  Fuzzer utils module: {imported_utils}")
    print(f"  Anvil executable:    {shutil.which('anvil')}")
    print(f"  Anvil RPC client:    {client}")
    print(f"  Hardfork:            {preprocess.utils.ANVIL_HARDFORK}")
    print(f"  Runnable contracts:  {len(runnable)}")
    return str(client)


def write_csv(path: Path, rows: List[Dict[str, str]]) -> None:
    fields = [
        "address", "contract_name", "status", "exit_code", "elapsed_seconds",
        "is_proxy", "contract_factory", "report_generated", "report_file",
        "log_file", "reason",
    ]
    temp = path.with_suffix(".csv.tmp")
    with temp.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def write_summary(path: Path, dataset_rows: List[Dict[str, str]], result_rows: List[Dict[str, str]]) -> None:
    counts = Counter(row.get("status", "") for row in result_rows)
    summary = {
        "dataset_rows": len(dataset_rows),
        "complete_artifact_sets": sum(1 for row in dataset_rows if row.get("runnable") == "1"),
        "factory_metadata_present": sum(1 for row in dataset_rows if row.get("contract_factory")),
        "proxy_metadata_present": sum(1 for row in dataset_rows if row.get("is_proxy") == "1"),
        "result_rows_recorded": len(result_rows),
        "status_counts": dict(counts),
    }
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_existing_results(path: Path) -> Dict[str, Dict[str, str]]:
    if not path.is_file():
        return {}
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return {row["address"].lower(): row for row in csv.DictReader(f) if row.get("address")}


def stream_process(command: List[str], timeout: int, log_path: Path, env: Dict[str, str]):
    """Run main.py, stream output to console and log, and enforce per-contract timeout."""
    proc = subprocess.Popen(
        command,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )
    lines = queue.Queue()

    def reader():
        try:
            for line in proc.stdout:
                lines.put(line)
        finally:
            lines.put(None)

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()

    start = time.perf_counter()
    deadline = start + timeout
    eof = False
    timed_out = False
    interrupted = False

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        while not eof or proc.poll() is None:
            try:
                item = lines.get(timeout=0.2)
            except queue.Empty:
                item = "__QUEUE_EMPTY__"

            if item is None:
                eof = True
            elif item != "__QUEUE_EMPTY__":
                sys.stdout.write(item)
                sys.stdout.flush()
                log.write(item)
                log.flush()

            if proc.poll() is None and time.perf_counter() >= deadline and not timed_out:
                timed_out = True
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

            if proc.poll() is None and not interrupted:
                # KeyboardInterrupt is handled by the outer except below.
                pass

    reader_thread.join(timeout=2)
    return_code = proc.wait()
    elapsed = round(time.perf_counter() - start, 2)
    return return_code, timed_out, interrupted, elapsed


def run_one(row: Dict[str, str], args, run_dir: Path) -> Dict[str, str]:
    address = row["address"].lower()
    contract_name = row.get("contract_name", "") or address
    safe_contract = safe_name(contract_name)

    log_path = run_dir / "logs" / f"{address}.log"
    report_dir = run_dir / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)

    # TokenAuditor's original reporter names PDFs only by contract name.
    # Remove any stale same-name report and copy the fresh PDF to an address-keyed path.
    source_report = RESULT_DIR / f"{contract_name}_report.pdf"
    try:
        if source_report.exists():
            source_report.unlink()
    except OSError:
        pass

    # main.py currently forwards the CLI values to executor.fuzzing in swapped order:
    # fuzzing(exec_limit, TEST_EPOCHS, GENERATE_TX_PER_EPOCH, mode).
    # Thus -b receives max_epochs and -e receives mutation_batch to produce the
    # requested actual executor values. Keep this explicit until main.py is fixed.
    command = [
        sys.executable, "-u", "main.py",
        "-c", address,
        "-l", str(args.exec_limit),
        "-b", str(args.max_epochs),
        "-e", str(args.mutation_batch),
        "-m", "FORMAL",
    ]

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    no_proxy = [x.strip() for x in env.get("NO_PROXY", "").split(",") if x.strip()]
    for host in ("127.0.0.1", "localhost"):
        if host not in no_proxy:
            no_proxy.append(host)
    env["NO_PROXY"] = ",".join(no_proxy)
    env["no_proxy"] = env["NO_PROXY"]

    before_pids = get_anvil_pids()
    start_epoch = time.time()
    status = "error"
    exit_code = ""
    reason = ""
    elapsed = 0.0
    timed_out = False

    try:
        code, timed_out, _, elapsed = stream_process(
            command, args.timeout, log_path, env
        )
        exit_code = str(code)
        if timed_out:
            status = "timeout"
            reason = f"Exceeded per-contract timeout of {args.timeout} seconds"
        elif code == 0:
            status = "completed"
        else:
            status = "failed"
            reason = f"main.py exited with code {code}"
    except KeyboardInterrupt:
        status = "interrupted"
        reason = "Interrupted by user (Ctrl+C); safe to resume with --resume-dir"
        raise
    except Exception as exc:
        status = "error"
        reason = str(exc)
    finally:
        cleanup_new_anvil(before_pids)

    report_file = ""
    report_generated = "0"
    if source_report.is_file() and source_report.stat().st_mtime >= start_epoch - 1:
        target = report_dir / f"{address}_{safe_contract}_report.pdf"
        shutil.copy2(source_report, target)
        report_file = str(target.relative_to(ROOT))
        report_generated = "1"

    return {
        "address": address,
        "contract_name": contract_name,
        "status": status,
        "exit_code": exit_code,
        "elapsed_seconds": str(elapsed),
        "is_proxy": row.get("is_proxy", ""),
        "contract_factory": row.get("contract_factory", ""),
        "report_generated": report_generated,
        "report_file": report_file,
        "log_file": str(log_path.relative_to(ROOT)),
        "reason": reason,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Run all 1,649 complete TokenAuditor contracts sequentially on Anvil."
    )
    parser.add_argument("--exec-limit", type=int, default=30,
                        help="Runtime limit per Oracle in seconds (default: 30)")
    parser.add_argument("--mutation-batch", type=int, default=10,
                        help="Actual mutation batch size (default: 10)")
    parser.add_argument("--max-epochs", type=int, default=5,
                        help="Actual maximum epochs per Oracle (default: 5)")
    parser.add_argument("--timeout", type=int, default=240,
                        help="Outer timeout per contract in seconds (default: 240)")
    parser.add_argument("--delay", type=float, default=0.3,
                        help="Pause between contracts in seconds (default: 0.3)")
    parser.add_argument("--limit", type=int, default=0,
                        help="Run only first N runnable contracts; 0 means all (default: all)")
    parser.add_argument("--exclude-factory", action="store_true",
                        help="Exclude records with non-empty contract_factory metadata")
    parser.add_argument("--exclude-proxy", action="store_true",
                        help="Exclude records marked as proxies")
    parser.add_argument("--preflight-only", action="store_true",
                        help="Check all files and Anvil startup, then exit without fuzzing")
    parser.add_argument("--resume-dir", type=Path, default=None,
                        help="Resume an existing batch_runs directory")
    args = parser.parse_args()

    if args.exec_limit <= 0 or args.mutation_batch <= 0 or args.max_epochs <= 0 or args.timeout <= 0:
        parser.error("time/batch/epoch values must be positive")

    dataset_rows = read_dataset()
    runnable = validate_artifacts(dataset_rows)

    if args.exclude_factory:
        runnable = [r for r in runnable if not r.get("contract_factory")]
    if args.exclude_proxy:
        runnable = [r for r in runnable if r.get("is_proxy") != "1"]
    if args.limit > 0:
        runnable = runnable[:args.limit]

    unresolved = [r for r in dataset_rows if r.get("runnable") != "1"]

    print("=" * 72)
    print("TokenAuditor full dataset batch on Anvil")
    print(f"Dataset rows:             {len(dataset_rows)}")
    print(f"Complete artifact sets:   {sum(1 for r in dataset_rows if r.get('runnable') == '1')}")
    print(f"Selected for this run:    {len(runnable)}")
    print(f"Unresolved/skipped:       {len(unresolved)}")
    print(f"Factory metadata present: {sum(1 for r in runnable if r.get('contract_factory'))}")
    print(f"Proxy metadata present:   {sum(1 for r in runnable if r.get('is_proxy') == '1')}")
    print("=" * 72)

    if args.resume_dir:
        run_dir = args.resume_dir.resolve()
        if not run_dir.is_dir():
            raise FileNotFoundError(f"Resume directory does not exist: {run_dir}")
        results_path = run_dir / "results.csv"
        if not results_path.is_file():
            raise FileNotFoundError(f"No results.csv in resume directory: {run_dir}")
    else:
        run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        run_dir = RUNS_ROOT / f"run_{run_id}"
        run_dir.mkdir(parents=True, exist_ok=False)
        results_path = run_dir / "results.csv"

    if args.preflight_only:
        client = preflight(runnable)
        print(f"\nPreflight only: no contracts were fuzzed. Anvil client: {client}")
        if not args.resume_dir:
            # Remove empty timestamped run folder created only for preflight.
            try:
                shutil.rmtree(run_dir)
            except OSError:
                pass
        return

    preflight(runnable)

    existing = load_existing_results(results_path) if args.resume_dir else {}
    result_map: Dict[str, Dict[str, str]] = dict(existing)

    # Record the one incomplete record explicitly in the 1,650-row result set.
    for row in unresolved:
        address = row["address"].lower()
        if address not in result_map:
            result_map[address] = {
                "address": address,
                "contract_name": row.get("contract_name", ""),
                "status": "skipped_incomplete_artifacts",
                "exit_code": "",
                "elapsed_seconds": "0",
                "is_proxy": row.get("is_proxy", ""),
                "contract_factory": row.get("contract_factory", ""),
                "report_generated": "0",
                "report_file": "",
                "log_file": "",
                "reason": row.get("reason", "No complete ABI/creationcode/constructor artifact set"),
            }

    # Skip already completed contracts on resume; failed/timeout/error/interrupted
    # records are retried automatically.
    completed_statuses = {"completed", "skipped_incomplete_artifacts", "skipped_by_filter"}
    todo = [r for r in runnable if result_map.get(r["address"].lower(), {}).get("status") not in completed_statuses]

    # Add explicit rows for optional filters so all 1,650 dataset entries remain accounted for.
    selected_set = {r["address"].lower() for r in runnable}
    if args.exclude_factory or args.exclude_proxy:
        for row in dataset_rows:
            addr = row["address"].lower()
            if row.get("runnable") == "1" and addr not in selected_set and addr not in result_map:
                result_map[addr] = {
                    "address": addr,
                    "contract_name": row.get("contract_name", ""),
                    "status": "skipped_by_filter",
                    "exit_code": "",
                    "elapsed_seconds": "0",
                    "is_proxy": row.get("is_proxy", ""),
                    "contract_factory": row.get("contract_factory", ""),
                    "report_generated": "0",
                    "report_file": "",
                    "log_file": "",
                    "reason": "Excluded by --exclude-factory/--exclude-proxy",
                }

    ordered_rows = {r["address"].lower(): r for r in dataset_rows}
    def persist():
        ordered = [
            result_map[a] for a in ordered_rows
            if a in result_map
        ]
        write_csv(results_path, ordered)
        write_summary(run_dir / "summary.json", dataset_rows, ordered)

    persist()

    if not todo:
        print("No pending contracts. Existing results already cover the selected set.")
        print(f"Results: {results_path}")
        return

    env_path = ROOT / "anvil.log"
    print(f"\nRun directory: {run_dir}")
    print(f"Results CSV:  {results_path}")
    print(f"Logs:         {run_dir / 'logs'}")
    print(f"Reports:      {run_dir / 'reports'}")
    print(f"Pending contracts: {len(todo)}")

    try:
        for index, row in enumerate(todo, start=1):
            address = row["address"].lower()
            print(
                f"\n[{index}/{len(todo)}] {row.get('contract_name','')} "
                f"{address} | factory={'yes' if row.get('contract_factory') else 'no'} "
                f"| proxy={row.get('is_proxy','0')}"
            )

            result = run_one(row, args, run_dir)
            result_map[address] = result
            persist()

            print(
                f"  RESULT: {result['status']} | "
                f"elapsed={result['elapsed_seconds']}s | "
                f"report={result['report_generated']}"
            )
            if result.get("reason"):
                print(f"  REASON: {result['reason']}")

            if result["status"] == "interrupted":
                break
            if args.delay > 0:
                time.sleep(args.delay)

    except KeyboardInterrupt:
        print("\nBatch interrupted by user. Completed rows are saved.")
        print("Resume with:")
        print(f'  python run_tokenauditor_batch.py --resume-dir "{run_dir}"')
    finally:
        # Ensure no newly spawned Anvil process remains after the final contract.
        # Each run_one already performs per-contract cleanup.
        pass

    final_rows = [result_map[a] for a in ordered_rows if a in result_map]
    persist()
    print("\n========== BATCH SUMMARY ==========")
    for status, count in sorted(Counter(r.get("status", "") for r in final_rows).items()):
        print(f"{status:32s} {count}")
    print(f"Result rows recorded: {len(final_rows)}/1650")
    print(f"Results: {results_path}")
    print(f"Summary: {run_dir / 'summary.json'}")
    print("NOTE: completed means main.py exited normally; it is not a vulnerability verdict.")


if __name__ == "__main__":
    main()
