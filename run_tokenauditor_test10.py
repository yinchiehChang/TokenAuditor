#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Anvil-compatible sequential smoke-test runner for the 10 prepared contracts.

Run from the TokenAuditor repository root:
    python run_tokenauditor_test10.py

The patched helper/utils.py starts/stops Anvil itself. Do not leave a manually
started Anvil running on port 8545 before launching this runner.

main.py currently forwards CLI values to executor.fuzzing in swapped order:
    fuzzing(EXEC_TIME_LIMIT, TEST_EPOCHS, GENERATE_TX_PER_EPOCH, MODE)
while fuzzing expects (runtime_limit, mutation_batch, max_mutation_epochs).
To obtain mutation_batch=10 and max_mutation_epochs=5, this runner passes:
    -b 5 -e 10
Do not "correct" this mapping without also fixing main.py.
"""

import argparse
import csv
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

ROOT = Path(__file__).resolve().parent
CSV_PATH = ROOT / "contracts" / "test10_addresses.csv"
LOG_DIR = ROOT / "test10_logs"
RESULT_CSV = ROOT / "test10_results.csv"


def get_anvil_pids():
    if psutil is None:
        return set()

    pids = set()
    for proc in psutil.process_iter(["pid", "cmdline", "name"]):
        try:
            cmdline = proc.info.get("cmdline") or []
            name = (proc.info.get("name") or "").lower()
            normalized_args = [
                str(arg).replace("\\", "/").rsplit("/", 1)[-1].lower()
                for arg in cmdline
            ]
            if name.startswith("anvil") or any(
                arg == "anvil" or arg.startswith("anvil.exe")
                for arg in normalized_args
            ):
                pids.add(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
    return pids


def cleanup_new_anvil(before_pids):
    """Stop only Anvil processes created after this contract started."""
    if psutil is None:
        print("  WARNING: psutil unavailable; cannot clean up orphan Anvil processes.")
        return

    new_pids = get_anvil_pids() - before_pids
    processes = []
    for pid in new_pids:
        try:
            proc = psutil.Process(pid)
            for child in proc.children(recursive=True):
                try:
                    child.terminate()
                    processes.append(child)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            proc.terminate()
            processes.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    if processes:
        _, alive = psutil.wait_procs(processes, timeout=3)
        for proc in alive:
            try:
                proc.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass


def load_addresses():
    if not CSV_PATH.is_file():
        raise FileNotFoundError(f"Missing {CSV_PATH}")
    with CSV_PATH.open("r", newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    addresses = [
        row["address"].strip()
        for row in rows
        if row.get("address", "").strip()
    ]
    if not addresses:
        raise RuntimeError("No addresses found in contracts/test10_addresses.csv")
    return addresses


def check_port_8545_free():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", 8545))
        except OSError:
            return
    raise RuntimeError(
        "127.0.0.1:8545 is already occupied. Stop the manually started Anvil "
        "or Ganache window with Ctrl+C, then run this test runner again."
    )


def check_environment(addresses):
    if not (ROOT / "main.py").is_file():
        raise RuntimeError(
            "Run this script from the TokenAuditor project root (main.py not found)."
        )

    if shutil.which("anvil") is None:
        raise RuntimeError(
            "`anvil` was not found in PATH. In PowerShell run `where.exe anvil` "
            "and add the Foundry bin directory to PATH."
        )

    utils_path = ROOT / "helper" / "utils.py"
    if not utils_path.is_file():
        raise RuntimeError(f"Missing {utils_path}")
    utils_text = utils_path.read_text(encoding="utf-8", errors="replace")
    if "ANVIL_HARDFORK" not in utils_text or "shutil.which" not in utils_text:
        raise RuntimeError(
            "helper/utils.py does not appear to be the Anvil replacement. "
            "Copy utils_anvil.py over helper/utils.py before running."
        )

    # Verify the module imported by the real Fuzzer path. Checking only the
    # helper/utils.py file on disk is insufficient if preprocess.py imports
    # the project-root utils.py instead.
    try:
        from fuzzer import preprocess as _preprocess
        imported_utils = Path(_preprocess.utils.__file__).resolve()
        expected_utils = utils_path.resolve()
    except Exception as exc:
        raise RuntimeError(
            f"Could not inspect fuzzer.preprocess utils import: {exc}"
        ) from exc

    if imported_utils != expected_utils:
        raise RuntimeError(
            "Fuzzer is not importing helper/utils.py. "
            f"Actual module: {imported_utils}; expected: {expected_utils}. "
            "Apply the Ganache import fix before running."
        )

    if psutil is None:
        raise RuntimeError(
            "psutil is required by TokenAuditor and this runner. Install it with pip."
        )

    missing = []
    for address in addresses:
        for folder, suffix in (
            ("abi", ".abi"),
            ("creationcode", ".bin"),
            ("constructor", ".txt"),
        ):
            path = ROOT / "contracts" / folder / f"{address}{suffix}"
            if not path.is_file():
                missing.append(str(path))
    if missing:
        raise RuntimeError(
            "Missing artifact files. Merge the Test10 package's contracts/ "
            "folders into this project. Examples: " + "; ".join(missing[:5])
        )

    check_port_8545_free()


def main():
    parser = argparse.ArgumentParser(
        description="Run a 10-contract TokenAuditor smoke test on Anvil."
    )
    parser.add_argument("--exec-limit", type=int, default=30,
                        help="Runtime limit per Oracle in seconds (default: 30)")
    parser.add_argument("--mutation-batch", type=int, default=10,
                        help="Actual mutation batch passed to executor (default: 10)")
    parser.add_argument("--max-epochs", type=int, default=5,
                        help="Actual maximum mutation epochs per Oracle (default: 5)")
    parser.add_argument("--timeout", type=int, default=180,
                        help="Outer timeout per contract (default: 180)")
    parser.add_argument("--limit", type=int, default=10,
                        help="Number of addresses to run (default: 10)")
    args = parser.parse_args()

    if args.exec_limit <= 0 or args.mutation_batch <= 0 or args.max_epochs <= 0:
        parser.error("--exec-limit, --mutation-batch and --max-epochs must be positive")

    addresses = load_addresses()[:args.limit]
    check_environment(addresses)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fields = [
        "address", "status", "exit_code", "elapsed_seconds", "log_file", "reason"
    ]

    with RESULT_CSV.open("w", newline="", encoding="utf-8-sig") as result_file:
        writer = csv.DictWriter(result_file, fieldnames=fields)
        writer.writeheader()
        result_file.flush()

        for index, address in enumerate(addresses, start=1):
            print(f"\n[{index}/{len(addresses)}] Running {address}")

            # main.py currently calls:
            # executor.fuzzing(exec_limit, args.epochs, args.batch_size, mode)
            # Therefore -e maps to actual mutation_batch, and -b maps to max_epochs.
            command = [
                sys.executable, "main.py",
                "-c", address,
                "-l", str(args.exec_limit),
                "-b", str(args.max_epochs),
                "-e", str(args.mutation_batch),
                "-m", "FORMAL",
            ]

            started = time.perf_counter()
            before_pids = get_anvil_pids()
            status = "error"
            exit_code = ""
            reason = ""
            output = ""

            try:
                completed = subprocess.run(
                    command,
                    cwd=str(ROOT),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=args.timeout,
                )
                output = completed.stdout or ""
                exit_code = completed.returncode
                if completed.returncode == 0:
                    status = "completed"
                else:
                    status = "failed"
                    reason = f"main.py exited with code {completed.returncode}"

            except subprocess.TimeoutExpired as exc:
                status = "timeout"
                partial = exc.stdout or ""
                if isinstance(partial, bytes):
                    partial = partial.decode("utf-8", "replace")
                output = partial
                reason = f"Exceeded outer timeout of {args.timeout} seconds"

            except Exception as exc:
                status = "error"
                reason = str(exc)
                output = str(exc)

            finally:
                cleanup_new_anvil(before_pids)

            elapsed = round(time.perf_counter() - started, 2)
            log_path = LOG_DIR / f"{address}.log"
            log_path.write_text(output, encoding="utf-8", errors="replace")

            row = {
                "address": address,
                "status": status,
                "exit_code": exit_code,
                "elapsed_seconds": elapsed,
                "log_file": str(log_path.relative_to(ROOT)),
                "reason": reason,
            }
            writer.writerow(row)
            result_file.flush()

            print(f"  Status: {status}; elapsed: {elapsed}s")
            if reason:
                print(f"  Reason: {reason}")
            print(f"  Log: {log_path}")

    print("\nSmoke test finished.")
    print(f"Results: {RESULT_CSV}")
    print(f"Logs:    {LOG_DIR}")
    print("NOTE: completed means main.py exited normally; it is not a vulnerability verdict.")


if __name__ == "__main__":
    main()
