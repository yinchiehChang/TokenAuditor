TokenAuditor Full 1,650-Record Anvil Batch Package
===================================================

What is included
----------------
- 1,650 dataset manifest rows.
- 1,649 complete ABI / Creation Bytecode / Constructor Arguments sets.
- The one unresolved Launcher record is retained in all_contracts.csv and will
  be marked skipped_incomplete_artifacts by the batch runner.
- Anvil import-path fixes to prevent the old project-root Ganache utils.py
  from being used.
- Strict RPC client identity check: helper/utils.py refuses a non-Anvil node.
- run_tokenauditor_batch.py: sequential, resumable full-dataset runner.
- main.py is not modified. The runner compensates for the original main.py
  argument forwarding order when setting mutation batch and maximum epochs.

Install / overlay
-----------------
1. Back up your current TokenAuditor project.
2. Extract this ZIP into the TokenAuditor project root and merge/overwrite.
3. Ensure your current PowerShell session can find Anvil:
       $env:Path = "$env:USERPROFILE\.foundry\bin;$env:Path"
       where.exe anvil
       anvil --version
4. Ensure no manually started node is listening on 127.0.0.1:8545.
5. The package overlays:
       contracts/abi/
       contracts/creationcode/
       contracts/constructor/
       contracts/all_contracts.csv
       contracts/all_contracts.txt
       fuzzer/preprocess.py
       helper/deployer.py
       helper/utils.py
       utils.py
       evaluation/verify_dataset_contract_deployed.py
       run_tokenauditor_batch.py

Preflight
---------
Run this first; it does not fuzz any contract. It starts and stops Anvil once
through the same Fuzzer network_prepare() function:
       python run_tokenauditor_batch.py --preflight-only

Full run
--------
Run all 1,649 complete artifact sets:
       python run_tokenauditor_batch.py

Default parameters:
       --exec-limit 30       runtime limit per Oracle
       --mutation-batch 10   transaction batch size
       --max-epochs 5        maximum epochs per Oracle
       --timeout 240         outer timeout per contract
       --delay 0.3           pause between contracts

The runner processes contracts sequentially because they share RPC port 8545.
It includes factory-marked and proxy-marked contracts by default and records
their metadata in results.csv. They are not filtered out.

Test a smaller slice if needed:
       python run_tokenauditor_batch.py --limit 10

Resume after Ctrl+C, timeout, or machine restart:
The run creates batch_runs/run_YYYYMMDD_HHMMSS/.
Use the exact folder printed by the runner:
       python run_tokenauditor_batch.py --resume-dir "batch_runs\run_YYYYMMDD_HHMMSS"

On resume, contracts already marked `completed` and the incomplete Launcher
record are skipped. Failed, timed-out, and interrupted records are retried.

Outputs per run
---------------
batch_runs/<run_id>/
  results.csv       incremental results for all 1,650 records
  summary.json      status counts, updated after each contract
  logs/<address>.log
  reports/<address>_<contract_name>_report.pdf

Important interpretation notes
-------------------------------
- The dataset has 1,650 rows but only 1,649 complete artifact sets. The
  unresolved Launcher contract is not deployed; it is explicitly recorded as
  skipped_incomplete_artifacts.
- The manifest has 1,068 records with a non-empty contract_factory field and
  2 records marked Proxy=1. These records are INCLUDED by default but flagged.
  Factory-created contracts may require factory initialization or external
  dependencies that a standalone local deployment does not reproduce. Treat
  their deployment/fuzzing results separately; do not interpret their failure
  as a general EVM incompatibility.
- TokenAuditor replaces address-typed constructor parameters with OWNER_ADDRESS
  in fuzzer/preprocess.py. This is inherited behavior of the original tool and
  can change constructor semantics, especially for factory-related contracts.
- The TokenAuditor reporter names PDFs only by ContractName. The batch runner
  copies each fresh PDF immediately to an address-keyed filename so duplicate
  contract names do not overwrite each other's archived reports.
- `completed` means main.py exited with code 0. It does not by itself mean a
  vulnerability was found, nor prove all four Oracles reported a meaningful
  result. Inspect the PDF and per-address log.
- The runner does not use batch_run_ta.py because its Windows cleanup logic
  kills node.exe broadly. It only terminates Anvil processes created during
  the current contract run.
- Run on a stable machine/power supply. The job may take hours. Progress is
  saved after every contract, and it can be resumed.
