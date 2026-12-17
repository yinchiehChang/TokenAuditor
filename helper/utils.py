# -*- coding: utf-8 -*-
"""
Anvil backend for TokenAuditor.

Drop-in replacement for the original helper/utils.py.
Keeps the existing RPC endpoint (127.0.0.1:8545), chain ID 1337,
15,000,000 block gas limit, zero gas price, and the original OWNER,
ATTACKER, USER addresses.

Anvil runs with the Osaka EVM hardfork, auto-impersonation, and step tracing.
The three TokenAuditor test accounts are funded through anvil_setBalance.
"""

from env import *

import shutil
import socket

# TokenAuditor talks to the local Anvil RPC directly. If the Windows CMD
# session also has HTTP_PROXY/HTTPS_PROXY set for internet access, make sure
# localhost is bypassed by Requests (including helper/deployer.py).
_no_proxy_hosts = ["127.0.0.1", "localhost"]
for _var in ("NO_PROXY", "no_proxy"):
    _existing = [
        item.strip()
        for item in os.environ.get(_var, "").split(",")
        if item.strip()
    ]
    for _host in _no_proxy_hosts:
        if _host not in _existing:
            _existing.append(_host)
    os.environ[_var] = ",".join(_existing)


ANVIL_RPC_URL = "http://127.0.0.1:8545"
ANVIL_CHAIN_ID = 1337
ANVIL_HARDFORK = "osaka"
ANVIL_BLOCK_GAS_LIMIT = 15000000

# Preserve the original Ganache test-account balance (in wei).
DEFAULT_TEST_BALANCE_WEI = int(
    "1000000000000000000000000000000000000000"
)

_ANVIL_LOG_PATH = os.path.join(CUR_PATH, "anvil.log")


def _rpc_call(method: str, params=None, timeout: int = 5):
    """Send one JSON-RPC request to the local Anvil node."""
    if params is None:
        params = []

    response = requests.post(
        ANVIL_RPC_URL,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params,
        },
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()

    if "error" in payload:
        raise RuntimeError(
            f"Anvil RPC {method} failed: {payload['error']}"
        )

    if "result" not in payload:
        raise RuntimeError(
            f"Invalid Anvil RPC response for {method}: {payload}"
        )

    return payload["result"]


def _check_rpc_port_free():
    """Fail early rather than accidentally reusing another node on port 8545."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        try:
            sock.connect(("127.0.0.1", 8545))
        except OSError:
            return
        raise RuntimeError(
            "Port 8545 is already occupied. Stop the existing Ganache/Anvil "
            "process before starting TokenAuditor."
        )


def _read_anvil_log_tail(max_lines: int = 30) -> str:
    try:
        with open(_ANVIL_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-max_lines:])
    except OSError:
        return "(Anvil log is unavailable.)"


def _wait_for_anvil(process, timeout_seconds: int = 30):
    """Wait for Anvil JSON-RPC readiness and verify the configured chain ID."""
    deadline = time.time() + timeout_seconds
    last_error = None

    while time.time() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                "Anvil exited during startup.\n"
                + _read_anvil_log_tail()
            )

        try:
            chain_id_hex = _rpc_call("eth_chainId")
            chain_id = int(chain_id_hex, 16)
            if chain_id != ANVIL_CHAIN_ID:
                raise RuntimeError(
                    f"Unexpected Anvil chain ID {chain_id}; "
                    f"expected {ANVIL_CHAIN_ID}."
                )

            client_version = _rpc_call("web3_clientVersion")
            if "anvil" not in str(client_version).lower():
                raise RuntimeError(
                    "Refusing to use a non-Anvil RPC endpoint. "
                    f"Expected Anvil, received: {client_version}"
                )

            logging.info("Verified Anvil client: %s", client_version)
            return
        except RuntimeError:
            raise
        except Exception as exc:
            last_error = exc
            time.sleep(0.25)

    raise RuntimeError(
        f"Anvil did not become ready within {timeout_seconds}s. "
        f"Last RPC error: {last_error}\n"
        + _read_anvil_log_tail()
    )


def _fund_test_accounts():
    """Fund and verify the three unlocked/impersonated TokenAuditor accounts."""
    test_addresses = [
        OWNER_ADDRESS,
        ATTACKER_ADDRESS,
        USER_ADDRESS,
    ]
    balance_hex = hex(DEFAULT_TEST_BALANCE_WEI)

    for address in test_addresses:
        _rpc_call("anvil_setBalance", [address, balance_hex])
        actual_hex = _rpc_call("eth_getBalance", [address, "latest"])
        actual_balance = int(actual_hex, 16)

        if actual_balance != DEFAULT_TEST_BALANCE_WEI:
            raise RuntimeError(
                f"Failed to fund Anvil test account {address}: "
                f"expected {DEFAULT_TEST_BALANCE_WEI}, got {actual_balance}"
            )

        logging.info(
            "Anvil test account funded: %s (%s wei)",
            address,
            actual_balance,
        )


def network_setting():
    """
    Start Anvil as a drop-in replacement for Ganache.

    `--auto-impersonate` allows Web3.py eth_sendTransaction calls from the
    existing OWNER/ATTACKER/USER addresses without importing private keys.
    This matches how TokenAuditor uses Ganache's unlocked test accounts.
    """
    anvil_path = shutil.which("anvil")
    if not anvil_path:
        raise RuntimeError(
            "Cannot find `anvil` in PATH. Install Foundry/Anvil and make sure "
            "the Foundry bin directory is included in Windows PATH. "
            "Check with `where anvil` in CMD."
        )

    _check_rpc_port_free()

    anvil_cmd = [
        anvil_path,
        "--host", "127.0.0.1",
        "--port", "8545",
        "--chain-id", str(ANVIL_CHAIN_ID),
        "--hardfork", ANVIL_HARDFORK,
        "--gas-limit", str(ANVIL_BLOCK_GAS_LIMIT),
        "--gas-price", "0",
        "--block-base-fee-per-gas", "0",
        "--auto-impersonate",
        "--steps-tracing",
    ]

    logging.info("Starting Anvil: %s", " ".join(anvil_cmd))

    creation_flags = 0
    if os.name == "nt":
        creation_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    try:
        log_handle = open(_ANVIL_LOG_PATH, "a", encoding="utf-8")
        process = subprocess.Popen(
            anvil_cmd,
            cwd=CUR_PATH,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            shell=False,
            creationflags=creation_flags,
        )
        # The child has inherited the output handle; the parent can close its copy.
        log_handle.close()
    except Exception as exc:
        raise RuntimeError(f"Failed to start Anvil: {exc}") from exc

    try:
        _wait_for_anvil(process)
        _fund_test_accounts()
        logging.info(
            "Anvil ready: chain_id=%s, hardfork=%s, rpc=%s",
            ANVIL_CHAIN_ID,
            ANVIL_HARDFORK,
            ANVIL_RPC_URL,
        )
        return process
    except Exception:
        network_kill(process)
        raise


def network_kill(process: any):
    """Stop only the Anvil process started by network_setting()."""
    if process is None:
        return

    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        logging.info("Anvil instance stopped.")
    except Exception as exc:
        logging.warning("Error stopping Anvil: %s", exc)


def tuple_dfs(abi_dict: dict) -> list:
    type_list = []
    for dic in abi_dict["components"]:
        if dic["type"] == "tuple" or dic["type"] == "tuple[]":
            type_list.append(tuple_dfs(dic))
        else:
            type_list.append(dic["type"])
    return list(type_list)


def constructor_detect(load_json: dict) -> list:
    constructor_type = []
    for dic in load_json:
        if dic["type"] == "constructor":
            inputs = dic["inputs"]
            for inp_dic in inputs:
                inp_type = inp_dic["type"]
                if inp_type == "tuple" or inp_type == "tuple[]":
                    constructor_type.append(tuple_dfs(inp_dic))
                else:
                    constructor_type.append(inp_type)
    logging.info("utils: constructor_detect build list[type]")
    return list(constructor_type)
