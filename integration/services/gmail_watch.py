"""
Gmail Watch service for managing Gmail push notifications via Cloud Pub/Sub.
Handles watch setup, renewal, and stopping for real-time email notifications.
"""
import httpx
from typing import Dict, Any
from django.conf import settings
from django.utils import timezone
from datetime import timedelta, datetime, timezone as dt_timezone
import logging

from integration.models import GmailAccount, ServiceAccountConfig
from integration.services.gmail_oauth import GmailOAuthService

logger = logging.getLogger(__name__)


class GmailWatchService:
    """
    Service for managing Gmail push notifications (watch).
    Gmail sends notifications to Cloud Pub/Sub when new emails arrive.
    """

    # Gmail watch API endpoints
    WATCH_URL = "https://gmail.googleapis.com/gmail/v1/users/me/watch"
    STOP_URL = "https://gmail.googleapis.com/gmail/v1/users/me/stop"

    @staticmethod
    async def setup_watch(gmail_account: GmailAccount) -> Dict[str, Any]:
        """
        Set up Gmail push notifications for real-time email detection.
        Gmail will send notifications to Cloud Pub/Sub when emails arrive.

        Watch expires after 7 days maximum - needs to be renewed periodically.

        Args:
            gmail_account: GmailAccount instance to set up watch for

        Returns:
            Watch response data with historyId and expiration

        Raises:
            Exception: If watch setup fails
        """
        # Get valid access token (refreshes if needed)
        access_token = await GmailOAuthService.get_valid_access_token(gmail_account)

        # Pub/Sub topic name from settings
        topic_name = settings.GMAIL_PUBSUB_TOPIC

        # Request body
        watch_request = {
            "topicName": topic_name,
            "labelIds": ["INBOX"],  # Only watch INBOX (not sent, drafts, etc.)
        }

        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    GmailWatchService.WATCH_URL,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                    },
                    json=watch_request,
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

            # Parse response
            history_id = data.get("historyId")
            expiration = data.get("expiration")  # Unix timestamp in milliseconds

            # Convert expiration to datetime
            if expiration:
                expiration_dt = datetime.fromtimestamp(
                    int(expiration) / 1000, tz=dt_timezone.utc
                )
            else:
                # Default to 7 days from now if not provided
                expiration_dt = timezone.now() + timedelta(days=7)

            # Update gmail account
            gmail_account.history_id = history_id
            gmail_account.watch_expiration = expiration_dt
            gmail_account.is_watching = True
            gmail_account.save(update_fields=['history_id', 'watch_expiration', 'is_watching'])

            logger.info(
                f"Successfully set up watch for {gmail_account.email_address}. "
                f"Expires at: {expiration_dt}"
            )

            return {
                "success": True,
                "history_id": history_id,
                "expiration": expiration_dt,
                "email": gmail_account.email_address,
            }

        except httpx.HTTPStatusError as e:
            error_detail = e.response.text
            logger.error(
                f"Failed to set up watch for {gmail_account.email_address}: "
                f"{e.response.status_code} - {error_detail}"
            )
            raise Exception(f"Gmail watch setup failed: {error_detail}")

        except Exception as e:
            logger.error(
                f"Unexpected error setting up watch for {gmail_account.email_address}: {e}",
                exc_info=True
            )
            raise

    @staticmethod
    async def stop_watch(gmail_account: GmailAccount) -> Dict[str, Any]:
        """
        Stop Gmail push notifications for an account.
        Call this when disconnecting a Gmail account.

        Args:
            gmail_account: GmailAccount instance to stop watch for

        Returns:
            Success status dictionary

        Raises:
            Exception: If stop fails
        """
        try:
            # Get valid access token
            access_token = await GmailOAuthService.get_valid_access_token(gmail_account)

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    GmailWatchService.STOP_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=30.0,
                )
                response.raise_for_status()

            # Update gmail account
            gmail_account.is_watching = False
            gmail_account.watch_expiration = None
            gmail_account.save(update_fields=['is_watching', 'watch_expiration'])

            logger.info(f"Successfully stopped watch for {gmail_account.email_address}")

            return {
                "success": True,
                "email": gmail_account.email_address,
                "message": "Watch stopped successfully"
            }

        except httpx.HTTPStatusError as e:
            # Gmail returns 404 if no watch is active - that's fine
            if e.response.status_code == 404:
                logger.info(f"No active watch for {gmail_account.email_address} - already stopped")
                gmail_account.is_watching = False
                gmail_account.watch_expiration = None
                gmail_account.save(update_fields=['is_watching', 'watch_expiration'])
                return {"success": True, "message": "No active watch to stop"}

            error_detail = e.response.text
            logger.error(
                f"Failed to stop watch for {gmail_account.email_address}: "
                f"{e.response.status_code} - {error_detail}"
            )
            raise Exception(f"Gmail watch stop failed: {error_detail}")

        except Exception as e:
            logger.error(
                f"Unexpected error stopping watch for {gmail_account.email_address}: {e}",
                exc_info=True
            )
            # Don't raise - we'll mark as not watching anyway
            gmail_account.is_watching = False
            gmail_account.save(update_fields=['is_watching'])
            return {"success": False, "error": str(e)}

    @staticmethod
    async def renew_watch(gmail_account: GmailAccount) -> Dict[str, Any]:
        """
        Renew an expiring watch.
        Gmail watches expire after 7 days - call this before expiration.

        Args:
            gmail_account: GmailAccount instance to renew watch for

        Returns:
            Watch response data

        Raises:
            Exception: If renewal fails
        """
        logger.info(f"Renewing watch for {gmail_account.email_address}")

        # Setup watch again (Gmail handles renewal by creating new watch)
        result = await GmailWatchService.setup_watch(gmail_account)

        logger.info(
            f"Successfully renewed watch for {gmail_account.email_address}. "
            f"New expiration: {result['expiration']}"
        )

        return result

    @staticmethod
    def is_watch_expiring_soon(gmail_account: GmailAccount, hours: int = 24) -> bool:
        """
        Check if watch is expiring within the specified hours.

        Args:
            gmail_account: GmailAccount instance
            hours: Number of hours to check (default: 24)

        Returns:
            True if watch expires within specified hours
        """
        if not gmail_account.watch_expiration:
            return True  # No expiration set = needs renewal

        threshold = timezone.now() + timedelta(hours=hours)
        is_expiring = gmail_account.watch_expiration <= threshold

        if is_expiring:
            logger.info(
                f"Watch for {gmail_account.email_address} is expiring soon. "
                f"Expires at: {gmail_account.watch_expiration}"
            )

        return is_expiring

    @staticmethod
    async def renew_all_expiring_watches(hours: int = 24) -> Dict[str, Any]:
        """
        Renew all watches that are expiring within specified hours.
        Called by Celery beat task daily.

        Renews both OAuth GmailAccount watches AND ServiceAccountConfig watches.

        Args:
            hours: Renew watches expiring within this many hours

        Returns:
            Summary of renewal results
        """
        from asgiref.sync import sync_to_async

        threshold = timezone.now() + timedelta(hours=hours)

        # Fetch expiring OAuth accounts (exclude service account sentinels)
        @sync_to_async
        def get_expiring_accounts():
            return list(
                GmailAccount.objects.filter(
                    is_active=True,
                    is_watching=True,
                    watch_expiration__lte=threshold,
                ).exclude(is_service_account=True)
            )

        # Fetch expiring service account configs
        @sync_to_async
        def get_expiring_service_accounts():
            return list(
                ServiceAccountConfig.objects.filter(
                    is_active=True,
                    is_watching=True,
                    watch_expiration__lte=threshold,
                )
            )

        expiring_accounts = await get_expiring_accounts()
        expiring_sa_configs = await get_expiring_service_accounts()

        results = {
            "total": len(expiring_accounts) + len(expiring_sa_configs),
            "renewed": 0,
            "failed": 0,
            "errors": [],
            "oauth_renewed": 0,
            "service_account_renewed": 0,
        }

        # Renew OAuth account watches
        for account in expiring_accounts:
            try:
                await GmailWatchService.renew_watch(account)
                results["renewed"] += 1
                results["oauth_renewed"] += 1
            except Exception as e:
                results["failed"] += 1
                results["errors"].append({
                    "email": account.email_address,
                    "error": str(e),
                    "type": "oauth",
                })
                logger.error(
                    f"Failed to renew watch for {account.email_address}: {e}",
                    exc_info=True
                )

        # Renew service account watches
        for sa_config in expiring_sa_configs:
            try:
                await GmailWatchService.setup_watch_service_account(sa_config)
                results["renewed"] += 1
                results["service_account_renewed"] += 1
                logger.info(
                    f"Renewed service account watch for {sa_config.delegated_user_email}"
                )
            except Exception as e:
                results["failed"] += 1
                results["errors"].append({
                    "email": sa_config.delegated_user_email,
                    "error": str(e),
                    "type": "service_account",
                })
                logger.error(
                    f"Failed to renew service account watch for "
                    f"{sa_config.delegated_user_email}: {e}",
                    exc_info=True
                )

        logger.info(
            f"Watch renewal completed. Total: {results['total']}, "
            f"Renewed: {results['renewed']} "
            f"(OAuth: {results['oauth_renewed']}, SA: {results['service_account_renewed']}), "
            f"Failed: {results['failed']}"
        )

        return results

    @staticmethod
    def get_watch_status(gmail_account: GmailAccount) -> Dict[str, Any]:
        """
        Get current watch status for an account.

        Args:
            gmail_account: GmailAccount instance

        Returns:
            Dictionary with watch status details
        """
        if not gmail_account.is_watching:
            return {
                "is_watching": False,
                "status": "inactive",
                "message": "Watch is not active"
            }

        if not gmail_account.watch_expiration:
            return {
                "is_watching": True,
                "status": "active_no_expiration",
                "message": "Watch is active but no expiration set"
            }

        now = timezone.now()
        time_remaining = gmail_account.watch_expiration - now

        if time_remaining.total_seconds() < 0:
            return {
                "is_watching": True,
                "status": "expired",
                "watch_expiration": gmail_account.watch_expiration,
                "message": "Watch has expired and needs renewal"
            }

        hours_remaining = time_remaining.total_seconds() / 3600

        return {
            "is_watching": True,
            "status": "active",
            "watch_expiration": gmail_account.watch_expiration,
            "hours_remaining": round(hours_remaining, 2),
            "expires_soon": hours_remaining < 24,
            "message": f"Watch active. Expires in {round(hours_remaining, 1)} hours"
        }

    # =========================================================================
    # Service Account Watch Methods
    # =========================================================================

    @staticmethod
    async def setup_watch_service_account(config: ServiceAccountConfig) -> dict:
        """
        Set up Gmail push notifications using service account credentials.

        Args:
            config: ServiceAccountConfig instance

        Returns:
            Watch response data
        """
        from integration.services.gmail_service_account import GmailServiceAccountService
        from asgiref.sync import sync_to_async

        access_token = await sync_to_async(GmailServiceAccountService.get_access_token)(config)
        topic_name = settings.GMAIL_PUBSUB_TOPIC

        watch_request = {
            "topicName": topic_name,
            "labelIds": ["INBOX"],
        }

        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    GmailWatchService.WATCH_URL,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "application/json",
                    },
                    json=watch_request,
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()

            history_id = data.get("historyId")
            expiration = data.get("expiration")

            if expiration:
                expiration_dt = datetime.fromtimestamp(
                    int(expiration) / 1000, tz=dt_timezone.utc
                )
            else:
                expiration_dt = timezone.now() + timedelta(days=7)

            config.history_id = history_id
            config.watch_expiration = expiration_dt
            config.is_watching = True

            @sync_to_async
            def save_config():
                config.save(update_fields=["history_id", "watch_expiration", "is_watching"])

            await save_config()

            logger.info(
                f"Set up watch for service account ({config.delegated_user_email}). "
                f"Expires at: {expiration_dt}"
            )

            return {
                "success": True,
                "history_id": history_id,
                "expiration": expiration_dt,
                "email": config.delegated_user_email,
            }

        except httpx.HTTPStatusError as e:
            error_detail = e.response.text
            logger.error(f"Failed to set up service account watch: {e.response.status_code} - {error_detail}")
            raise Exception(f"Gmail watch setup failed: {error_detail}")

    @staticmethod
    async def stop_watch_service_account(config: ServiceAccountConfig) -> dict:
        """Stop Gmail push notifications for service account."""
        from integration.services.gmail_service_account import GmailServiceAccountService
        from asgiref.sync import sync_to_async

        try:
            access_token = await sync_to_async(GmailServiceAccountService.get_access_token)(config)

            async with httpx.AsyncClient() as client:
                response = await client.post(
                    GmailWatchService.STOP_URL,
                    headers={"Authorization": f"Bearer {access_token}"},
                    timeout=30.0,
                )
                response.raise_for_status()

            config.is_watching = False
            config.watch_expiration = None

            @sync_to_async
            def save_config():
                config.save(update_fields=["is_watching", "watch_expiration"])

            await save_config()

            logger.info(f"Stopped watch for service account ({config.delegated_user_email})")
            return {"success": True, "email": config.delegated_user_email}

        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                config.is_watching = False
                config.watch_expiration = None
                await sync_to_async(config.save)(update_fields=["is_watching", "watch_expiration"])
                return {"success": True, "message": "No active watch to stop"}
            raise

        except Exception as e:
            logger.error(f"Failed to stop service account watch: {e}", exc_info=True)
            config.is_watching = False
            await sync_to_async(config.save)(update_fields=["is_watching"])
            return {"success": False, "error": str(e)}
