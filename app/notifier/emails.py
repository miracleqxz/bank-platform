"""Building and sending the e-mails about a transfer."""

import smtplib
from email.message import EmailMessage

import config


def emails_for(event):
    """Returns a list of (username, subject, text) for a transfer event."""
    amount, fee, transfer_id = event["amount"], event["fee"], event["transfer_id"]

    if event["status"] == "completed":
        return [
            (event["from"], "Transfer sent",
             f"You sent {amount} to {event['to']}. Bank fee: {fee}.\nTransfer ID: {transfer_id}"),
            (event["to"], "Money received",
             f"You received {amount - fee} from {event['from']}.\nTransfer ID: {transfer_id}"),
        ]

    reason = event.get("reason") or "unknown reason"
    return [
        (event["from"], "Transfer failed",
         f"Your transfer of {amount} to {event['to']} failed: {reason}.\nTransfer ID: {transfer_id}"),
    ]


def send(username, subject, text):
    message = EmailMessage()
    message["From"] = config.MAIL_FROM
    # Accounts have no e-mail address yet; Mailpit accepts any address
    message["To"] = f"{username}@{config.MAIL_DOMAIN}"
    message["Subject"] = subject
    message.set_content(text)

    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as smtp:
        if config.SMTP_STARTTLS:
            smtp.starttls()
        if config.SMTP_USER:
            smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
        smtp.send_message(message)
