"""Token encryption helpers for connected social accounts.

We reuse the same Fernet key (`SLACK_ENCRYPTION_KEY`) the integration app
uses for Slack/Gmail so operators have one key to rotate rather than three.
The helpers here are thin re-exports so social-app code never reaches into
the integration package directly.
"""

from integration.utils.encryption import decrypt_token, encrypt_token

__all__ = ["encrypt_token", "decrypt_token"]
