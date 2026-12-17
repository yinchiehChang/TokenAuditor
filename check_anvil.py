#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check Anvil RPC, account impersonation, Osaka opcodes, snapshots and traces.

Run from the TokenAuditor project root while Anvil is running:
    python check_anvil.py
"""

import json
import sys
import requests
import os

# Do not route local Anvil JSON-RPC requests through the internet proxy.
for _var in ("NO_PROXY", "no_proxy"):
    _existing = [
        item.strip()
        for item in os.environ.get(_var, "").split(",")
        if item.strip()
    ]
    for _host in ("127.0.0.1", "localhost"):
        if _host not in _existing:
            _existing.append(_host)
    os.environ[_var] = ",".join(_existing)

from env import OWNER_ADDRESS, ATTACKER_ADDRESS, USER_ADDRESS

RPC = "http://127.0.0.1:8545"
BALANCE = int("1000000000000000000000000000000000000000")


def rpc(method, params=None):
    response = requests.post(
        RPC,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params or [],
        },
        timeout=10,
    )
    response.raise_for_status()
    data = response.json()
    if "error" in data:
        raise RuntimeError(f"{method}: {data['error']}")
    return data["result"]


def main():
    chain_id = int(rpc("eth_chainId"), 16)
    assert chain_id == 1337, f"Expected chain ID 1337, got {chain_id}"
    print("[PASS] RPC connected; chain ID = 1337")

    for address in (OWNER_ADDRESS, ATTACKER_ADDRESS, USER_ADDRESS):
        rpc("anvil_setBalance", [address, hex(BALANCE)])
        actual = int(rpc("eth_getBalance", [address, "latest"]), 16)
        assert actual == BALANCE, f"Balance setup failed for {address}"
    print("[PASS] OWNER / ATTACKER / USER funded")

    probe = "0x000000000000000000000000000000000000dEaD"

    # PUSH0 (Shanghai) plus MCOPY (Cancun), both required by the recovered set.
    rpc("anvil_setCode", [probe, "0x5f5f5f5e00"])
    result = rpc("eth_call", [{"to": probe, "data": "0x"}, "latest"])
    assert result == "0x", f"PUSH0/MCOPY probe failed: {result}"
    print("[PASS] PUSH0 and MCOPY execute under configured Osaka rules")

    # A tiny runtime contract which returns 32 zero bytes.
    rpc("anvil_setCode", [probe, "0x600060005260206000f3"])

    snapshot = rpc("evm_snapshot")
    print("[PASS] evm_snapshot")

    tx_hash = rpc("eth_sendTransaction", [{
        "from": OWNER_ADDRESS,
        "to": probe,
        "gas": hex(100000),
        "gasPrice": "0x0",
        "value": "0x0",
        "data": "0x",
    }])

    receipt = rpc("eth_getTransactionReceipt", [tx_hash])
    assert receipt is not None, "Transaction receipt not found"
    assert int(receipt["status"], 16) == 1, "Probe transaction failed"
    print("[PASS] eth_sendTransaction from impersonated OWNER")

    trace = rpc("debug_traceTransaction", [tx_hash])
    assert isinstance(trace, dict), "debug_traceTransaction did not return an object"
    assert "structLogs" in trace, "Trace has no structLogs; check --steps-tracing"
    print(f"[PASS] debug_traceTransaction; structLogs={len(trace['structLogs'])}")

    reverted = rpc("evm_revert", [snapshot])
    assert reverted is True, f"evm_revert returned {reverted}"
    print("[PASS] evm_revert")

    print("\nAll Anvil compatibility checks passed.")
    print("You can now run: python run_tokenauditor_test10.py")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\n[FAIL] {exc}", file=sys.stderr)
        sys.exit(1)
