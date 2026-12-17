TokenAuditor Ganache import fix
================================

Root cause found in the uploaded TokenAuditor.zip
--------------------------------------------------
The project contained TWO different utils.py files:

1. Project-root utils.py:
       utils.py
   Its network_setting() explicitly builds and launches:
       ganache-cli ... --hardfork london ...

2. Anvil replacement:
       helper/utils.py
   Its network_setting() launches anvil with --hardfork osaka.

The actual Fuzzer import in the uploaded project was:
       fuzzer/preprocess.py:
           from helper import deployer
           import utils

Because `import utils` is an absolute top-level import, Python loaded the
project-root `utils.py`, not `helper/utils.py`. Then
fuzzer.preprocess.network_prepare() called utils.network_setting(), which
started Ganache. This is the direct cause of the Ganache process observed on
127.0.0.1:8545.

The same import mistake existed in helper/deployer.py (`import utils`), though
that module only uses constructor_detect() in its current code.

There was also a separate Ganache launcher in
evaluation/verify_dataset_contract_deployed.py. It is not the normal main.py
Fuzzer path, but it would start Ganache if that evaluation script were run.

Files in this patch
-------------------
- fuzzer/preprocess.py:
    changes to `from helper import deployer, utils`
- helper/deployer.py:
    changes to `from helper import utils`
- utils.py (project root):
    replaces the old Ganache implementation with a compatibility shim
    re-exporting helper.utils functions
- evaluation/verify_dataset_contract_deployed.py:
    delegates node startup/shutdown to helper.utils (Anvil)
- run_tokenauditor_test10.py:
    adds a runtime import-path assertion, so it refuses to run if Fuzzer
    imports the wrong utils.py

How to apply
------------
1. Back up these files in your TokenAuditor project:
       utils.py
       fuzzer/preprocess.py
       helper/deployer.py
       evaluation/verify_dataset_contract_deployed.py
       run_tokenauditor_test10.py

2. Extract this ZIP into the TokenAuditor project root and overwrite the
   corresponding files.

3. In PowerShell, from the project root, run:
       python -c "import fuzzer.preprocess as p; print(p.utils.__file__)"
   Expected:
       ...\TokenAuditor\helper\utils.py

4. Ensure Anvil is on PATH in the current PowerShell:
       $env:Path = "$env:USERPROFILE\.foundry\bin;$env:Path"
       where.exe anvil

5. Ensure port 8545 is free, then test:
       python -c "import helper.utils as u; p=u.network_setting(); print(u._rpc_call('web3_clientVersion')); u.network_kill(p)"
   Expected client string contains:
       anvil/v1.10.1

6. Run one contract:
       python -u main.py -c 0x02d8c23b08d64d1df26dc0f2e14733fb584014c1 -l 30 -b 10 -e 10

Important
---------
The old root utils.py was the direct Ganache launcher. Do not merely delete it:
other scripts import its constructor_detect/tuple_dfs functions. This patch
keeps those helpers available while routing them to helper.utils.

The evaluation verifier is patched too, so it no longer has its own hard-coded
Ganache startup. batch_run_ta.py does not start Ganache, but its Windows cleanup
command `taskkill /F /IM node.exe` is broad and should not be used for this
Anvil-based test workflow.
