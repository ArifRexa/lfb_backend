#!/usr/bin/env python3
"""
Standalone Gmail Service Account Test Script.

Tests your Google Workspace service account setup WITHOUT Django.
Run this BEFORE adding anything to Django to catch issues early.

Usage:
    python test_gmail_service_account.py /path/to/service-account-key.json user@yourcompany.com

    # With optional GCP project ID (for Pub/Sub test):
    python test_gmail_service_account.py /path/to/key.json user@company.com --gcp-project your-project-id
"""

import sys
import json
import argparse


def print_header(title):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}\n")


def print_pass(msg):
    print(f"  [PASS] {msg}")


def print_fail(msg):
    print(f"  [FAIL] {msg}")


def print_warn(msg):
    print(f"  [WARN] {msg}")


def print_info(msg):
    print(f"  [INFO] {msg}")


# =========================================================================
# Test 1: Check dependencies
# =========================================================================
def test_dependencies():
    print_header("Test 1: Check Python Dependencies")

    missing = []

    try:
        import google.oauth2.service_account  # noqa: F401
        print_pass("google-auth installed")
    except ImportError:
        print_fail("google-auth NOT installed")
        missing.append("google-auth")

    try:
        import googleapiclient.discovery  # noqa: F401
        print_pass("google-api-python-client installed")
    except ImportError:
        print_fail("google-api-python-client NOT installed")
        missing.append("google-api-python-client")

    try:
        import google.auth.transport.requests  # noqa: F401
        print_pass("google-auth transport available")
    except ImportError:
        print_fail("google-auth transport NOT available")
        missing.append("google-auth-httplib2")

    if missing:
        print(f"\n  Fix: pip install {' '.join(missing)}")
        print(f"  Or:  uv add {' '.join(missing)}")
        return False

    return True


# =========================================================================
# Test 2: Load and validate JSON key
# =========================================================================
def test_json_key(key_path):
    print_header("Test 2: Load Service Account JSON Key")

    try:
        with open(key_path) as f:
            key_data = json.load(f)
        print_pass(f"File loaded: {key_path}")
    except FileNotFoundError:
        print_fail(f"File not found: {key_path}")
        return None
    except json.JSONDecodeError as e:
        print_fail(f"Invalid JSON: {e}")
        return None

    # Check required fields
    required_fields = [
        "type", "project_id", "private_key_id", "private_key",
        "client_email", "client_id", "auth_uri", "token_uri",
    ]

    all_ok = True
    for field in required_fields:
        if field in key_data:
            if field == "private_key":
                # Don't print the actual key
                key_preview = key_data[field][:50] + "..."
                print_pass(f"Field '{field}': present ({len(key_data[field])} chars)")
            elif field == "private_key_id":
                print_pass(f"Field '{field}': {key_data[field][:8]}...")
            else:
                print_pass(f"Field '{field}': {key_data[field]}")
        else:
            print_fail(f"Field '{field}': MISSING")
            all_ok = False

    if key_data.get("type") != "service_account":
        print_fail(f"Key type is '{key_data.get('type')}', expected 'service_account'")
        print_info("Make sure you downloaded a SERVICE ACCOUNT key, not an OAuth client key")
        all_ok = False

    if all_ok:
        print_info(f"Service Account Email: {key_data.get('client_email')}")
        print_info(f"Client ID (for domain delegation): {key_data.get('client_id')}")
        print_info(f"GCP Project: {key_data.get('project_id')}")

    return key_data if all_ok else None


# =========================================================================
# Test 3: Create credentials with domain-wide delegation
# =========================================================================
def test_credentials(key_data, delegated_user):
    print_header("Test 3: Create Credentials with Domain-Wide Delegation")

    from google.oauth2 import service_account

    SCOPES = [
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.modify",
    ]

    try:
        credentials = service_account.Credentials.from_service_account_info(
            key_data,
            scopes=SCOPES,
        )
        print_pass("Base credentials created")
    except Exception as e:
        print_fail(f"Failed to create credentials: {e}")
        return None

    try:
        delegated_credentials = credentials.with_subject(delegated_user)
        print_pass(f"Delegated credentials created for: {delegated_user}")
    except Exception as e:
        print_fail(f"Failed to set delegation subject: {e}")
        print_info("This usually means the private key is malformed")
        return None

    # Try to get an access token (this actually calls Google's token endpoint)
    try:
        import google.auth.transport.requests
        request = google.auth.transport.requests.Request()
        delegated_credentials.refresh(request)
        print_pass(f"Access token obtained (expires: {delegated_credentials.expiry})")
        print_pass(f"Token preview: {delegated_credentials.token[:20]}...")
    except Exception as e:
        error_str = str(e)
        print_fail(f"Failed to get access token: {error_str}")

        # Provide specific debugging help
        if "unauthorized_client" in error_str:
            print()
            print_fail("DOMAIN-WIDE DELEGATION IS NOT CONFIGURED CORRECTLY")
            print()
            print_info("Fix this in Google Workspace Admin Console:")
            print_info("  1. Go to: https://admin.google.com/")
            print_info("  2. Security > Access and data control > API Controls")
            print_info("  3. Manage Domain Wide Delegation")
            print_info("  4. Add new or update existing entry:")
            print_info(f"     Client ID: {key_data.get('client_id')}")
            print_info("     Scopes: https://www.googleapis.com/auth/gmail.readonly,https://www.googleapis.com/auth/gmail.modify")
            print_info("  5. Wait 5-10 minutes for propagation")

        elif "invalid_grant" in error_str:
            print()
            print_info("Possible causes:")
            print_info(f"  - User '{delegated_user}' does not exist in your Workspace domain")
            print_info("  - The service account is not authorized for this domain")
            print_info("  - Clock skew between your server and Google")

        elif "access_denied" in error_str:
            print()
            print_info("Possible causes:")
            print_info("  - Domain-wide delegation not enabled on the service account")
            print_info("  - Go to GCP Console > IAM > Service Accounts")
            print_info("  - Click on the service account > Show Advanced > Enable delegation")

        return None

    return delegated_credentials


# =========================================================================
# Test 4: Gmail API - Get Profile
# =========================================================================
def test_gmail_profile(credentials, delegated_user):
    print_header("Test 4: Gmail API - Get User Profile")

    from googleapiclient.discovery import build

    try:
        service = build("gmail", "v1", credentials=credentials)
        print_pass("Gmail API service built")
    except Exception as e:
        print_fail(f"Failed to build Gmail service: {e}")
        return False

    try:
        profile = service.users().getProfile(userId="me").execute()
        print_pass(f"Email Address: {profile.get('emailAddress')}")
        print_pass(f"Total Messages: {profile.get('messagesTotal')}")
        print_pass(f"Total Threads: {profile.get('threadsTotal')}")
        print_pass(f"History ID: {profile.get('historyId')}")

        if profile.get("emailAddress") != delegated_user:
            print_warn(
                f"Profile email '{profile.get('emailAddress')}' != "
                f"delegated user '{delegated_user}'"
            )
            print_info("This might be OK if the email has aliases")

        return profile

    except Exception as e:
        error_str = str(e)
        print_fail(f"Gmail API call failed: {error_str}")

        if "403" in error_str or "Forbidden" in error_str:
            print()
            print_info("403 Forbidden usually means:")
            print_info("  - Gmail API not enabled in GCP project")
            print_info("  - Fix: GCP Console > APIs & Services > Library > Gmail API > Enable")
            print()
            print_info("  OR: Scopes not authorized in Workspace Admin")
            print_info("  Fix: Admin Console > Security > API Controls > Domain-wide Delegation")
            print_info(f"  Ensure Client ID {credentials._subject} has gmail scopes")

        elif "404" in error_str:
            print_info(f"User '{delegated_user}' not found. Check the email is correct.")

        return False


# =========================================================================
# Test 5: Gmail API - List Recent Emails
# =========================================================================
def test_list_emails(credentials):
    print_header("Test 5: Gmail API - List Recent Emails (last 5)")

    from googleapiclient.discovery import build

    try:
        service = build("gmail", "v1", credentials=credentials)
        results = service.users().messages().list(
            userId="me",
            maxResults=5,
            labelIds=["INBOX"],
        ).execute()

        messages = results.get("messages", [])
        print_pass(f"Found {len(messages)} recent messages in INBOX")

        if not messages:
            print_warn("Inbox is empty - no messages to show")
            return True

        # Fetch details for each message
        for msg in messages[:5]:
            msg_detail = service.users().messages().get(
                userId="me",
                id=msg["id"],
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            ).execute()

            headers = {
                h["name"]: h["value"]
                for h in msg_detail.get("payload", {}).get("headers", [])
            }

            subject = headers.get("Subject", "(no subject)")
            sender = headers.get("From", "(unknown)")
            date = headers.get("Date", "")

            # Truncate long subjects
            if len(subject) > 60:
                subject = subject[:57] + "..."

            print_info(f"  From: {sender}")
            print_info(f"  Subject: {subject}")
            print_info(f"  Date: {date}")
            print_info(f"  Message ID: {msg['id']}")
            print()

        return True

    except Exception as e:
        print_fail(f"Failed to list emails: {e}")
        return False


# =========================================================================
# Test 6: Gmail API - Fetch History (incremental sync test)
# =========================================================================
def test_history_api(credentials, history_id):
    print_header("Test 6: Gmail API - History API (Incremental Sync)")

    if not history_id:
        print_warn("No history ID available, skipping")
        return True

    from googleapiclient.discovery import build

    try:
        service = build("gmail", "v1", credentials=credentials)
        results = service.users().history().list(
            userId="me",
            startHistoryId=history_id,
            historyTypes=["messageAdded"],
        ).execute()

        history = results.get("history", [])
        new_history_id = results.get("historyId")

        print_pass(f"History API working")
        print_info(f"  Current history ID: {history_id}")
        print_info(f"  New history ID: {new_history_id}")
        print_info(f"  History records: {len(history)}")

        total_new = 0
        for record in history:
            added = record.get("messagesAdded", [])
            total_new += len(added)

        print_info(f"  New messages since last check: {total_new}")

        return True

    except Exception as e:
        error_str = str(e)
        if "404" in error_str or "historyId" in error_str.lower():
            print_warn("History ID is too old or invalid (this is normal for first run)")
            print_info("The system will auto-initialize on first Pub/Sub notification")
            return True
        else:
            print_fail(f"History API failed: {e}")
            return False


# =========================================================================
# Test 7: Pub/Sub Topic Access (optional)
# =========================================================================
def test_pubsub_topic(key_data, gcp_project_id):
    print_header("Test 7: Pub/Sub Topic Check (Optional)")

    if not gcp_project_id:
        print_warn("No --gcp-project provided, skipping Pub/Sub test")
        print_info("Provide --gcp-project YOUR_PROJECT_ID to test Pub/Sub")
        return True

    topic_name = f"projects/marine-order-484308-e9/topics/gmail-notifications"

    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        credentials = service_account.Credentials.from_service_account_info(
            key_data,
            scopes=["https://www.googleapis.com/auth/pubsub"],
        )

        service = build("pubsub", "v1", credentials=credentials)

        # Try to get the topic
        topic = service.projects().topics().get(topic=topic_name).execute()
        print_pass(f"Topic exists: {topic.get('name')}")
        return True

    except Exception as e:
        error_str = str(e)
        if "404" in error_str:
            print_fail(f"Topic not found: {topic_name}")
            print()
            print_info("Create the topic in GCP Console:")
            print_info("  1. Go to: Pub/Sub > Topics")
            print_info("  2. Create Topic: gmail-notifications")
            print_info("  3. Grant gmail-api-push@system.gserviceaccount.com Pub/Sub Publisher role")
        elif "403" in error_str:
            print_warn(f"No permission to check topic (this is OK if topic exists)")
            print_info("The service account may not have Pub/Sub access, but that's fine")
            print_info("Gmail uses its own service account to publish to the topic")
            print_info("Your service account only needs Gmail scopes, not Pub/Sub")
        else:
            print_fail(f"Pub/Sub check failed: {e}")

        return False


# =========================================================================
# Test 8: Gmail Watch setup (dry run)
# =========================================================================
def test_watch_setup(credentials, gcp_project_id):
    print_header("Test 8: Gmail Watch Setup (Dry Run)")

    if not gcp_project_id:
        print_warn("No --gcp-project provided, skipping watch test")
        return True

    topic_name = f"projects/marine-order-484308-e9/topics/gmail-notifications"

    from googleapiclient.discovery import build

    try:
        service = build("gmail", "v1", credentials=credentials)

        # Actually set up the watch
        result = service.users().watch(
            userId="me",
            body={
                "topicName": topic_name,
                "labelIds": ["INBOX"],
            }
        ).execute()

        history_id = result.get("historyId")
        expiration = result.get("expiration")

        print_pass("Watch setup successful!")
        print_info(f"  History ID: {history_id}")
        print_info(f"  Expiration (ms): {expiration}")

        if expiration:
            from datetime import datetime
            exp_dt = datetime.fromtimestamp(int(expiration) / 1000)
            print_info(f"  Expires at: {exp_dt}")
            print_info(f"  (Watch must be renewed before expiration, max 7 days)")

        print()
        print_info("Gmail will now push notifications to your Pub/Sub topic")
        print_info("Make sure your Pub/Sub subscription points to your webhook URL")

        return True

    except Exception as e:
        error_str = str(e)
        print_fail(f"Watch setup failed: {error_str}")

        if "not authorized" in error_str.lower() or "403" in error_str:
            print()
            print_info("Possible causes:")
            print_info(f"  - Topic '{topic_name}' does not exist")
            print_info("  - gmail-api-push@system.gserviceaccount.com not granted Publisher role")
            print_info("  - Service account doesn't have gmail.modify scope")

        elif "404" in error_str and "topic" in error_str.lower():
            print_info(f"  Topic not found: {topic_name}")
            print_info("  Create it in GCP Console > Pub/Sub > Topics")

        return False


# =========================================================================
# Main
# =========================================================================
def main():
    parser = argparse.ArgumentParser(
        description="Test Gmail Service Account setup (standalone, no Django needed)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Basic test (credentials + Gmail API):
  python test_gmail_service_account.py ./sa-key.json inbox@company.com

  # Full test including Pub/Sub and Watch setup:
  python test_gmail_service_account.py ./sa-key.json inbox@company.com --gcp-project my-project-id --setup-watch
        """,
    )

    parser.add_argument("key_file", help="Path to service account JSON key file")
    parser.add_argument("delegated_user", help="Workspace email to impersonate (e.g., inbox@company.com)")
    parser.add_argument("--gcp-project", help="GCP project ID (for Pub/Sub and watch tests)")
    parser.add_argument("--setup-watch", action="store_true", help="Actually set up Gmail watch (not just dry run)")

    args = parser.parse_args()

    print()
    print("=" * 60)
    print("  Gmail Service Account Test Script")
    print("=" * 60)
    print(f"  Key File:       {args.key_file}")
    print(f"  Delegated User: {args.delegated_user}")
    print(f"  GCP Project:    {args.gcp_project or '(not provided)'}")
    print(f"  Setup Watch:    {args.setup_watch}")

    results = {}

    # Test 1: Dependencies
    results["dependencies"] = test_dependencies()
    if not results["dependencies"]:
        print("\n\nCannot continue without dependencies. Install them first.\n")
        sys.exit(1)

    # Test 2: JSON Key
    key_data = test_json_key(args.key_file)
    results["json_key"] = key_data is not None
    if not key_data:
        print("\n\nCannot continue without valid JSON key.\n")
        sys.exit(1)

    # Test 3: Credentials
    credentials = test_credentials(key_data, args.delegated_user)
    results["credentials"] = credentials is not None
    if not credentials:
        print("\n\nCannot continue without valid credentials.")
        print("Fix the domain-wide delegation issue above first.\n")
        sys.exit(1)

    # Test 4: Gmail Profile
    profile = test_gmail_profile(credentials, args.delegated_user)
    results["gmail_profile"] = profile is not False
    if not profile:
        print("\n\nGmail API not working. Fix the issue above first.\n")
        sys.exit(1)

    # Test 5: List Emails
    results["list_emails"] = test_list_emails(credentials)

    # Test 6: History API
    history_id = profile.get("historyId") if isinstance(profile, dict) else None
    results["history_api"] = test_history_api(credentials, history_id)

    # Test 7: Pub/Sub Topic
    results["pubsub_topic"] = test_pubsub_topic(key_data, args.gcp_project)

    # Test 8: Watch Setup
    if args.setup_watch and args.gcp_project:
        results["watch_setup"] = test_watch_setup(credentials, args.gcp_project)
    else:
        if args.gcp_project:
            print_header("Test 8: Gmail Watch Setup (Skipped)")
            print_info("Add --setup-watch flag to actually set up the watch")
            print_info(f"  python {sys.argv[0]} {args.key_file} {args.delegated_user} --gcp-project {args.gcp_project} --setup-watch")
        results["watch_setup"] = None

    # =====================================================================
    # Summary
    # =====================================================================
    print_header("SUMMARY")

    all_pass = True
    for test_name, result in results.items():
        if result is None:
            status = "SKIP"
        elif result:
            status = "PASS"
        else:
            status = "FAIL"
            all_pass = False

        label = test_name.replace("_", " ").title()
        print(f"  [{status}] {label}")

    print()
    if all_pass:
        print("  All tests passed! Your service account is ready.")
        print()
        print("  Next steps:")
        print("  1. Add credentials to Django Admin (ServiceAccountConfig)")
        print("     OR set GMAIL_SERVICE_ACCOUNT_FILE and GMAIL_DELEGATED_USER in .env")
        print("  2. Set up Pub/Sub subscription pointing to your webhook URL")
        print("  3. Run: python manage.py migrate")
        print("  4. Set up Gmail watch via API or Django admin")
    else:
        print("  Some tests failed. Fix the issues above and re-run.")

    print()


if __name__ == "__main__":
    main()
