"""
Token encryption utility for securing OAuth access tokens.
Uses Fernet symmetric encryption from the cryptography library.
"""
from cryptography.fernet import Fernet
from django.conf import settings
from typing import Optional
import logging

logger = logging.getLogger(__name__)


class TokenEncryption:
    """
    Utility class for encrypting and decrypting sensitive tokens.
    Uses Fernet (symmetric encryption) from the cryptography library.
    """

    @staticmethod
    def _get_cipher() -> Fernet:
        """
        Get Fernet cipher instance using encryption key from settings.

        Raises:
            ValueError: If SLACK_ENCRYPTION_KEY is not configured
        """
        encryption_key = getattr(settings, 'SLACK_ENCRYPTION_KEY', None)

        if not encryption_key:
            raise ValueError(
                "SLACK_ENCRYPTION_KEY not configured in settings. "
                "Generate one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            )

        # Ensure key is bytes
        if isinstance(encryption_key, str):
            encryption_key = encryption_key.encode()

        return Fernet(encryption_key)

    @staticmethod
    def encrypt_token(token: str) -> Optional[str]:
        """
        Encrypt a token string.

        Args:
            token: Plain text token to encrypt

        Returns:
            Encrypted token as string, or None if encryption fails
        """
        if not token:
            return None

        try:
            cipher = TokenEncryption._get_cipher()
            encrypted = cipher.encrypt(token.encode())
            return encrypted.decode()
        except Exception as e:
            logger.error(f"Failed to encrypt token: {e}")
            raise

    @staticmethod
    def decrypt_token(encrypted_token: str) -> Optional[str]:
        """
        Decrypt an encrypted token.

        Args:
            encrypted_token: Encrypted token string

        Returns:
            Decrypted plain text token, or None if decryption fails
        """
        if not encrypted_token:
            return None

        try:
            cipher = TokenEncryption._get_cipher()
            decrypted = cipher.decrypt(encrypted_token.encode())
            return decrypted.decode()
        except Exception as e:
            logger.error(f"Failed to decrypt token: {e}")
            raise


# Convenience functions
def encrypt_token(token: str) -> Optional[str]:
    """Encrypt a token string."""
    return TokenEncryption.encrypt_token(token)


def decrypt_token(encrypted_token: str) -> Optional[str]:
    """Decrypt an encrypted token."""
    return TokenEncryption.decrypt_token(encrypted_token)
