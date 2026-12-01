"""Executing one transfer in PostgreSQL."""

BANK = "BANK"  # the account that receives the fee


class TransferNotFound(Exception):
    pass


def process_transfer(conn, transfer_id):
    """Execute a pending transfer. Returns (transfer, already_done).

    Everything happens in one transaction with row locks (FOR UPDATE), so
    several workers can run in parallel without losing or doubling money.

    already_done=True means an earlier delivery of the same message has
    already finished this transfer; nothing is changed then.
    """
    with conn.transaction():
        transfer = conn.execute(
            "SELECT id::text AS id, from_user, to_user, amount, fee, status, failure_reason "
            "FROM transfers WHERE id = %s FOR UPDATE",
            (transfer_id,),
        ).fetchone()

        if transfer is None:
            raise TransferNotFound(transfer_id)
        if transfer["status"] != "pending":
            return transfer, True

        sender = transfer["from_user"]
        receiver = transfer["to_user"]
        amount = transfer["amount"]
        fee = transfer["fee"]

        # Lock the three accounts. Always in the same order (by username), like
        # the API does: two transactions can never wait for each other forever.
        rows = conn.execute(
            "SELECT username, own FROM users WHERE username = ANY(%s) ORDER BY username FOR UPDATE",
            ([sender, receiver, BANK],),
        ).fetchall()
        balance = {row["username"]: row["own"] for row in rows}

        if BANK not in balance:
            raise RuntimeError("the BANK account is missing")  # setup problem: retry, then DLQ

        if balance[sender] < amount:
            transfer["status"] = "failed"
            transfer["failure_reason"] = "insufficient funds"
        else:
            conn.execute("UPDATE users SET own = own - %s WHERE username = %s", (amount, sender))
            conn.execute("UPDATE users SET own = own + %s WHERE username = %s", (amount - fee, receiver))
            conn.execute("UPDATE users SET own = own + %s WHERE username = %s", (fee, BANK))
            transfer["status"] = "completed"

        conn.execute(
            "UPDATE transfers SET status = %s, failure_reason = %s, updated_at = now() WHERE id = %s",
            (transfer["status"], transfer["failure_reason"], transfer_id),
        )

    return transfer, False
