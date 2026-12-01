#!/usr/bin/env python3
"""Consistency load test for the bank: concurrent transfers must not create or lose money.

Creates test users, deposits money, fires concurrent transfers (some of them
sent twice with the same Idempotency-Key), waits until every transfer is
completed or failed, then checks:
  * every accepted transfer reached a final state
  * a repeated request with the same key returned the same transfer
  * no balance went negative
  * the test users' total decreased by exactly fee x completed transfers

Standard library only. Exit code 0 = consistent, 1 = problem found.

  python3 loadtest.py --url https://localhost --users 20 --transfers 1000 --concurrency 50
  python3 loadtest.py --url https://localhost --cacert "$(mkcert -CAROOT)/rootCA.pem"
"""

import argparse
import json
import random
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

PASSWORD = "loadtest-password"


def make_client(base_url, cacert):
    context = ssl.create_default_context(cafile=cacert) if base_url.startswith("https") else None

    def post(path, payload, headers=None):
        req = urllib.request.Request(
            f"{base_url}/api/{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", **(headers or {})},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30, context=context) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as err:
            try:
                return err.code, json.loads(err.read() or b"{}")
            except ValueError:
                return err.code, {}
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            return 0, {"msg": str(err)}

    return post


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="https://localhost", help="proxy base URL (without /api)")
    parser.add_argument("--cacert", help="CA bundle for a local TLS certificate (mkcert rootCA.pem)")
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--deposit", type=int, default=1000, help="initial balance per user")
    parser.add_argument("--transfers", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--duplicates", type=float, default=0.1, help="share of transfers sent twice")
    parser.add_argument("--timeout", type=int, default=180, help="seconds to wait for the workers")
    args = parser.parse_args()

    post = make_client(args.url.rstrip("/"), args.cacert)
    run = uuid.uuid4().hex[:6]
    users = [f"lt-{run}-{i}" for i in range(args.users)]
    creds = {u: {"username": u, "password": PASSWORD} for u in users}

    print(f"run {run}: creating {len(users)} users with balance {args.deposit}")
    for user in users:
        status, body = post("register", creds[user])
        assert status == 200, f"register {user}: {status} {body}"
        status, body = post("add", {**creds[user], "amount": args.deposit + 1})  # +1 deposit fee
        assert status == 200, f"deposit {user}: {status} {body}"

    def balances():
        result = {}
        for user in users:
            status, body = post("balance", creds[user])
            assert status == 200, f"balance {user}: {status} {body}"
            result[user] = body["Own"]
        return result

    before = balances()
    initial_total = sum(before.values())

    # --- fire transfers -------------------------------------------------------
    plan = []
    for _ in range(args.transfers):
        sender, receiver = random.sample(users, 2)
        plan.append((sender, receiver, random.randint(2, max(3, args.deposit // 5)), str(uuid.uuid4())))
    repeated = plan[: int(len(plan) * args.duplicates)]

    def submit(item):
        sender, receiver, amount, key = item
        status, body = post(
            "transfer",
            {**creds[sender], "to": receiver, "amount": amount},
            headers={"Idempotency-Key": key},
        )
        return key, sender, status, body

    print(f"submitting {len(plan)} transfers (+{len(repeated)} duplicates) with concurrency {args.concurrency}")
    started = time.monotonic()
    with ThreadPoolExecutor(args.concurrency) as pool:
        results = list(pool.map(submit, plan + repeated))
    print(f"submitted in {time.monotonic() - started:.1f}s; HTTP statuses: {dict(Counter(r[2] for r in results))}")

    problems = []
    ids_by_key = {}
    for key, sender, status, body in results:
        if status in (200, 202) and body.get("transfer_id"):
            previous = ids_by_key.setdefault(key, (body["transfer_id"], sender))
            if previous[0] != body["transfer_id"]:
                problems.append(f"Idempotency-Key {key} produced two transfers")
        elif status != 400:  # 400 = rejected up front (insufficient funds): expected
            problems.append(f"unexpected response {status}: {body.get('msg')}")

    # --- wait for the workers ---------------------------------------------------
    final = {}
    deadline = time.monotonic() + args.timeout

    def check(item):
        transfer_id, sender = item
        status, body = post("transfer_status", {**creds[sender], "transfer_id": transfer_id})
        return transfer_id, body.get("transfer_status") if status == 200 else None, body.get("fee", 0)

    waiting = list(ids_by_key.values())
    while waiting and time.monotonic() < deadline:
        with ThreadPoolExecutor(args.concurrency) as pool:
            checked = list(pool.map(check, waiting))
        for transfer_id, state, fee in checked:
            if state in ("completed", "failed"):
                final[transfer_id] = (state, fee)
        waiting = [item for item in waiting if item[0] not in final]
        if waiting:
            print(f"  {len(final)} done, {len(waiting)} pending...")
            time.sleep(2)
    if waiting:
        problems.append(f"{len(waiting)} transfers still pending after {args.timeout}s")

    # --- verify ------------------------------------------------------------------
    after = balances()
    final_total = sum(after.values())
    outcomes = Counter(state for state, _ in final.values())
    fees = sum(fee for state, fee in final.values() if state == "completed")

    negative = {u: b for u, b in after.items() if b < 0}
    if negative:
        problems.append(f"negative balances: {negative}")
    if not waiting and initial_total - final_total != fees:
        problems.append(f"money mismatch: total went {initial_total} -> {final_total}, expected fees {fees}")

    print(f"outcomes: {dict(outcomes)}; total {initial_total} -> {final_total}; fees collected {fees}")
    if problems:
        print("FAIL")
        for problem in problems[:20]:
            print(f"  - {problem}")
        return 1
    print("OK: balances are consistent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
