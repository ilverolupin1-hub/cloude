"""
Deploy ProductManager.sol to an EVM network using web3.py + solcx.

Usage:
  pip install web3 py-solc-x python-dotenv
  python scripts/deploy_contract.py
"""

import json
import os
from pathlib import Path

from dotenv import load_dotenv
from solcx import compile_source, install_solc

load_dotenv()

ETH_RPC_URL = os.environ["ETH_RPC_URL"]
ETH_PRIVATE_KEY = os.environ["ETH_PRIVATE_KEY"]
CONTRACT_FILE = Path(__file__).parent.parent / "contracts" / "ProductManager.sol"


def main():
    install_solc("0.8.20", show_progress=True)

    source = CONTRACT_FILE.read_text()
    compiled = compile_source(
        source,
        output_values=["abi", "bin"],
        solc_version="0.8.20",
    )
    contract_id, contract_interface = next(iter(compiled.items()))
    abi = contract_interface["abi"]
    bytecode = contract_interface["bin"]

    from web3 import Web3
    w3 = Web3(Web3.HTTPProvider(ETH_RPC_URL))
    assert w3.is_connected(), "Cannot connect to ETH node"

    account = w3.eth.account.from_key(ETH_PRIVATE_KEY)
    w3.eth.default_account = account.address
    print(f"Deploying from: {account.address}")
    print(f"Balance: {w3.from_wei(w3.eth.get_balance(account.address), 'ether')} ETH")

    contract = w3.eth.contract(abi=abi, bytecode=bytecode)
    tx = contract.constructor().build_transaction({
        "from": account.address,
        "nonce": w3.eth.get_transaction_count(account.address),
        "gas": 2_000_000,
        "gasPrice": w3.eth.gas_price,
    })
    signed = account.sign_transaction(tx)
    tx_hash = w3.eth.send_raw_transaction(signed.rawTransaction)
    print(f"TX hash: {tx_hash.hex()}")
    print("Waiting for receipt…")
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)
    addr = receipt.contractAddress
    print(f"✅ Contract deployed at: {addr}")

    out = {
        "address": addr,
        "abi": abi,
        "tx_hash": tx_hash.hex(),
        "block": receipt.blockNumber,
    }
    out_file = Path("contract_deployment.json")
    out_file.write_text(json.dumps(out, indent=2))
    print(f"Saved to {out_file}")


if __name__ == "__main__":
    main()
