"""
Vault Celery tasks — Phase 0 (mirror) and Phase A (reindex).

Phase 0: pull_vault fast-forwards the lfb-vault git repo into VAULT_PATH
every 5 minutes so other vault tools (added in Phase A) can read notes.

When Phase A lands, pull_vault will compare commit hashes before/after and
chain reindex_vault when content changes.
"""
import logging
import subprocess

from celery import shared_task
from django.conf import settings

logger = logging.getLogger(__name__)


def _run_git(vault_path: str, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", vault_path, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@shared_task(
    name="ai_agents.vault.pull_vault",
    bind=True,
    max_retries=1,
)
def pull_vault(self):
    """
    Fast-forward-only pull of the vault repo into VAULT_PATH.

    Returns a dict describing the outcome:
      - {"status": "up-to-date", "commit": <sha>}
      - {"status": "pulled", "commit_before": <sha>, "commit_after": <sha>}
      - {"status": "failed", "returncode": int, "stderr": str}
      - {"status": "error", "error": str}
    """
    vault_path = getattr(settings, "VAULT_PATH", "/opt/lfb-vault")

    try:
        head_before = _run_git(vault_path, "rev-parse", "HEAD")
        if head_before.returncode != 0:
            logger.error(
                "pull_vault: cannot read HEAD at %s: %s",
                vault_path,
                head_before.stderr.strip(),
            )
            return {"status": "error", "error": "not_a_git_repo", "path": vault_path}

        before_hash = head_before.stdout.strip()

        pull_result = _run_git(vault_path, "pull", "--ff-only")
        if pull_result.returncode != 0:
            logger.warning(
                "pull_vault: git pull failed rc=%s stderr=%s",
                pull_result.returncode,
                pull_result.stderr.strip(),
            )
            return {
                "status": "failed",
                "returncode": pull_result.returncode,
                "stderr": pull_result.stderr.strip(),
            }

        head_after = _run_git(vault_path, "rev-parse", "HEAD")
        after_hash = head_after.stdout.strip() if head_after.returncode == 0 else before_hash

        if before_hash == after_hash:
            logger.info("pull_vault: up-to-date (%s at %s)", vault_path, before_hash[:8])
            return {"status": "up-to-date", "commit": before_hash}

        logger.info(
            "pull_vault: pulled %s -> %s in %s",
            before_hash[:8],
            after_hash[:8],
            vault_path,
        )
        # New commits landed — kick off a reindex so Meilisearch reflects disk.
        reindex_vault.delay()
        return {
            "status": "pulled",
            "commit_before": before_hash,
            "commit_after": after_hash,
            "reindex_queued": True,
        }

    except FileNotFoundError:
        logger.error("pull_vault: git binary or vault path missing (%s)", vault_path)
        return {"status": "error", "error": "missing_git_or_path", "path": vault_path}
    except subprocess.TimeoutExpired:
        logger.error("pull_vault: git pull timed out for %s", vault_path)
        return {"status": "error", "error": "timeout"}
    except Exception as exc:
        logger.exception("pull_vault: unexpected error")
        return {"status": "error", "error": str(exc)}


@shared_task(
    name="ai_agents.vault.reindex_vault",
    bind=True,
    max_retries=1,
)
def reindex_vault(self):
    """
    Rebuild the Meilisearch vault index from the current filesystem state.

    Called automatically after pull_vault sees a new commit, and on-demand via
    the vault_reindex management command.
    """
    from ai_agents.vault import search as vault_search
    from ai_agents.vault.loader import VaultLoader

    try:
        VaultLoader.reset()  # drop mtime cache so every note is re-parsed
        result = vault_search.reindex()
        logger.info("reindex_vault: %s", result)
        return result
    except Exception as exc:
        logger.exception("reindex_vault: unexpected error")
        return {"status": "error", "error": str(exc)}
