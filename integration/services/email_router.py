"""
Email routing service — cascading strategies to link incoming emails to projects.

Runs after store_email_with_linking (which does fast SenderClientMapping / SenderProjectMapping
lookups). This service applies deeper heuristics: sender→client→project, thread continuation,
code extraction, and domain matching.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from integration.models.gmail import (
    GmailEmail,
    MappingConfidence,
    RoutingStatus,
    RoutingStrategy,
    SenderClientMapping,
    SenderProjectMapping,
)
from project.constants import ProjectStatusChoices

logger = logging.getLogger(__name__)

ACTIVE_PROJECT_STATUSES = [
    ProjectStatusChoices.APPROVED_BY_OWNER,
    ProjectStatusChoices.IN_PROGRESS,
    ProjectStatusChoices.REVIEW,
    ProjectStatusChoices.REVISION,
    ProjectStatusChoices.APPROVED,
    ProjectStatusChoices.COMPLETED,
    ProjectStatusChoices.BILLABLE,
    ProjectStatusChoices.BILLED,
    ProjectStatusChoices.PAID,
]

SKIP_SUBJECT_PREFIXES = [
    "automatic reply:",
    "auto-reply:",
    "out of office:",
    "out-of-office:",
    "undeliverable:",
    "delivery status notification",
    "mailer-daemon",
]

LFB_DOMAINS = {"wearelfb.com", "lfbdesign.com"}


@dataclass
class RoutingResult:
    """Result of routing an email through all strategies."""

    project: Optional[object] = None
    client: Optional[object] = None
    strategy: str = RoutingStrategy.NONE
    skipped: bool = False
    skip_reason: str = ""
    is_outbound: bool = False
    possible_projects: list = field(default_factory=list)


class EmailRoutingService:
    """Routes emails to projects using 4 cascading strategies."""

    @classmethod
    def route_email(cls, email: GmailEmail) -> RoutingResult:
        """
        Main entry point. Runs skip checks, then 4 strategies in cascade.
        Mutates and saves email with routing result.
        """
        result = RoutingResult()

        result.is_outbound = cls._is_outbound(email)
        if result.is_outbound:
            email.is_outbound = True

        if cls._should_skip(email):
            result.skipped = True
            result.skip_reason = "auto-reply or newsletter"
            email.routing_status = RoutingStatus.SKIPPED
            email.routing_strategy = RoutingStrategy.NONE
            email.save(
                update_fields=["routing_status", "routing_strategy", "is_outbound"]
            )
            return result

        sender_email = cls._get_effective_sender(email)

        # If store_email_with_linking already linked project, honor it
        if email.project_id:
            result.project = email.project
            result.client = email.client
            result.strategy = RoutingStrategy.SENDER_MATCH
            cls._finalize(email, result)
            return result

        # Strategy A: Sender → Client → Project
        cls._strategy_sender_client_project(email, sender_email, result)

        # Strategy B: Thread continuation
        if not result.project:
            cls._strategy_thread(email, result)

        # Strategy C: Code match in subject/body
        if not result.project:
            cls._strategy_code_match(email, result)

        # Strategy D: Domain match (client only)
        if not result.client:
            cls._strategy_domain(email, sender_email, result)

        cls._finalize(email, result)

        # Record mapping for future learning
        if result.project and result.strategy in (
            RoutingStrategy.SENDER_MATCH,
            RoutingStrategy.THREAD_MATCH,
            RoutingStrategy.CODE_MATCH,
        ):
            cls._record_mapping(sender_email, result.client, result.project)

        return result

    # ------------------------------------------------------------------ #
    # Strategy A: Sender → Client → Active Projects
    # ------------------------------------------------------------------ #

    @classmethod
    def _strategy_sender_client_project(
        cls, email: GmailEmail, sender_email: str, result: RoutingResult
    ):
        from integration.services.gmail_message_fetcher import (
            GmailMessageFetcherService,
        )

        client = email.client or GmailMessageFetcherService.auto_link_client(
            sender_email
        )
        if not client:
            return

        result.client = client

        from project.models import Project

        active_projects = list(
            Project.objects.filter(
                client=client,
                status__in=ACTIVE_PROJECT_STATUSES,
            ).only("id", "name", "code")
        )

        if len(active_projects) == 1:
            result.project = active_projects[0]
            result.strategy = RoutingStrategy.SENDER_MATCH
        elif len(active_projects) > 1:
            narrowed = cls._narrow_by_content(email, active_projects)
            if narrowed:
                result.project = narrowed
                result.strategy = RoutingStrategy.SENDER_MATCH
            else:
                result.possible_projects = [p.id for p in active_projects]
        # 0 active projects: client identified, no project

    @staticmethod
    def _narrow_by_content(email: GmailEmail, projects) -> Optional[object]:
        """Try to pick one project from ambiguous set using subject/body keywords."""
        text = f"{email.subject or ''} {(email.body_text or '')[:2000]}".lower()
        scores = []
        for p in projects:
            score = 0
            name_words = [w for w in (p.name or "").lower().split() if len(w) > 3]
            for word in name_words:
                if word in text:
                    score += 1
            if p.code and p.code.lower() in text:
                score += 5
            scores.append((score, p))
        scores.sort(key=lambda x: x[0], reverse=True)
        if scores and scores[0][0] > 0:
            if len(scores) < 2 or scores[0][0] > scores[1][0]:
                return scores[0][1]
        return None

    # ------------------------------------------------------------------ #
    # Strategy B: Thread continuation
    # ------------------------------------------------------------------ #

    @classmethod
    def _strategy_thread(cls, email: GmailEmail, result: RoutingResult):
        # Check if email_thread has a project
        if (
            email.email_thread_id
            and email.email_thread
            and email.email_thread.project_id
        ):
            result.project = email.email_thread.project
            result.client = result.client or email.email_thread.client
            result.strategy = RoutingStrategy.THREAD_MATCH
            return

        # Check In-Reply-To header → find parent email with project
        in_reply_to = cls._get_header(email, "In-Reply-To")
        if in_reply_to:
            parent = (
                GmailEmail.objects.filter(message_id=in_reply_to.strip("<>"))
                .select_related("project", "client")
                .first()
            )
            if parent and parent.project_id:
                result.project = parent.project
                result.client = result.client or parent.client
                result.strategy = RoutingStrategy.THREAD_MATCH
                return

        # Check same thread_id for any routed email
        if email.thread_id:
            sibling = (
                GmailEmail.objects.filter(
                    thread_id=email.thread_id,
                    project__isnull=False,
                )
                .exclude(pk=email.pk)
                .select_related("project", "client")
                .order_by("-received_at")
                .first()
            )
            if sibling:
                result.project = sibling.project
                result.client = result.client or sibling.client
                result.strategy = RoutingStrategy.THREAD_MATCH

    # ------------------------------------------------------------------ #
    # Strategy C: Code match in subject/body
    # ------------------------------------------------------------------ #

    @classmethod
    def _strategy_code_match(cls, email: GmailEmail, result: RoutingResult):
        text = f"{email.subject or ''} {(email.body_text or '')[:2000]}"
        project = cls._find_project_by_codes(text)
        if project:
            result.project = project
            result.client = result.client or getattr(project, "client", None)
            result.strategy = RoutingStrategy.CODE_MATCH

    @staticmethod
    def _find_project_by_codes(text: str):
        """Scan text for known code patterns and look up associated projects."""
        from billing.models import Bill
        from project.models import Project
        from purchase_order.models import Order as PurchaseOrder
        from quoting.models import Quote

        # Quote codes: QT-XXXXX
        qt_matches = re.findall(r"\bQT-\d{3,6}\b", text, re.IGNORECASE)
        for code in qt_matches:
            quote = (
                Quote.objects.filter(code__iexact=code)
                .select_related("project")
                .first()
            )
            if quote and quote.project_id:
                return quote.project

        # PO codes: numeric, look for "PO-XXXX" or "PO #XXXX" patterns
        po_matches = re.findall(r"\bPO[-#\s]?(\d{3,6})\b", text, re.IGNORECASE)
        for code_num in po_matches:
            po = (
                PurchaseOrder.objects.filter(code=int(code_num))
                .select_related("task__project")
                .first()
            )
            if po and po.project_id:
                return po.project

        # Bill/Invoice codes
        bill_matches = re.findall(r"\bINV[-#\s]?(\d{3,6})\b", text, re.IGNORECASE)
        for code_num in bill_matches:
            bill = (
                Bill.objects.filter(code__icontains=code_num)
                .select_related("project")
                .first()
            )
            if bill and bill.project_id:
                return bill.project

        # Project codes: direct match (various formats)
        project_code_matches = re.findall(r"\bPRJ[-#]?\d{3,6}\b", text, re.IGNORECASE)
        for code in project_code_matches:
            project = Project.objects.filter(code__iexact=code).first()
            if project:
                return project

        return None

    # ------------------------------------------------------------------ #
    # Strategy D: Domain match
    # ------------------------------------------------------------------ #

    @classmethod
    def _strategy_domain(
        cls, email: GmailEmail, sender_email: str, result: RoutingResult
    ):
        domain = cls._extract_domain(sender_email)
        if not domain or domain in LFB_DOMAINS:
            return

        # Check SenderClientMapping for any sender with same domain
        mapping = (
            SenderClientMapping.objects.filter(
                sender_email__iendswith=f"@{domain}",
                is_active=True,
            )
            .select_related("client")
            .first()
        )
        if mapping:
            result.client = mapping.client
            result.strategy = RoutingStrategy.DOMAIN_MATCH
            return

        # Check ClientProfile for domain match
        from client.models import ClientProfile

        profile = (
            ClientProfile.objects.filter(email__iendswith=f"@{domain}")
            .select_related("user")
            .first()
        )
        if profile:
            result.client = profile.user
            result.strategy = RoutingStrategy.DOMAIN_MATCH

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    @classmethod
    def _should_skip(cls, email: GmailEmail) -> bool:
        subject = (email.subject or "").lower().strip()
        for prefix in SKIP_SUBJECT_PREFIXES:
            if subject.startswith(prefix):
                return True

        headers = email.raw_headers or {}
        if isinstance(headers, list):
            header_dict = {
                h.get("name", "").lower(): h.get("value", "") for h in headers
            }
        else:
            header_dict = {k.lower(): v for k, v in headers.items()}

        if header_dict.get("auto-submitted", "").lower() not in ("", "no"):
            return True
        if header_dict.get("list-unsubscribe"):
            sender = email.sender_email or ""
            from integration.services.gmail_message_fetcher import (
                GmailMessageFetcherService,
            )

            if not GmailMessageFetcherService.auto_link_client(sender):
                return True

        return False

    @staticmethod
    def _is_outbound(email: GmailEmail) -> bool:
        labels = email.gmail_labels or []
        return "SENT" in labels

    @staticmethod
    def _is_internal_sender(email: GmailEmail) -> bool:
        domain = EmailRoutingService._extract_domain(email.sender_email or "")
        return domain in LFB_DOMAINS

    @classmethod
    def _get_effective_sender(cls, email: GmailEmail) -> str:
        """Extract original sender from forwarded emails, fall back to sender_email."""
        body = (email.body_text or "")[:3000]
        fwd_pattern = re.search(
            r"(?:From|De):\s*.*?([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)",
            body,
        )
        subject = (email.subject or "").lower()
        if ("fwd:" in subject or "forwarded" in subject) and fwd_pattern:
            return fwd_pattern.group(1).lower()
        return (email.sender_email or "").lower()

    @staticmethod
    def _get_header(email: GmailEmail, name: str) -> Optional[str]:
        headers = email.raw_headers or {}
        if isinstance(headers, list):
            for h in headers:
                if h.get("name", "").lower() == name.lower():
                    return h.get("value", "")
        elif isinstance(headers, dict):
            return headers.get(name, headers.get(name.lower()))
        return None

    @staticmethod
    def _extract_domain(email_addr: str) -> Optional[str]:
        if "@" in email_addr:
            return email_addr.split("@")[-1].lower()
        return None

    @classmethod
    def _finalize(cls, email: GmailEmail, result: RoutingResult):
        """Persist routing result to email."""
        update_fields = [
            "routing_status",
            "routing_strategy",
            "is_outbound",
            "possible_projects",
        ]

        email.routing_strategy = result.strategy
        email.is_outbound = result.is_outbound
        email.possible_projects = result.possible_projects

        if result.project:
            email.routing_status = RoutingStatus.AUTO_ROUTED
            if not email.project_id:
                email.project = result.project
                update_fields.append("project")
        else:
            email.routing_status = RoutingStatus.UNROUTED

        if result.client and not email.client_id:
            email.client = result.client
            update_fields.append("client")

        email.save(update_fields=update_fields)

        logger.info(
            f"Email {email.pk} routed: status={email.routing_status}, "
            f"strategy={email.routing_strategy}, project={email.project_id}"
        )

    @classmethod
    def _record_mapping(cls, sender_email: str, client, project):
        """Record or update sender→project mapping for learning."""
        if not sender_email or not project:
            return
        domain = cls._extract_domain(sender_email) or ""
        mapping, created = SenderProjectMapping.objects.get_or_create(
            sender_email=sender_email.lower(),
            project=project,
            defaults={
                "sender_domain": domain,
                "client": client,
                "confidence": MappingConfidence.AUTO,
                "times_used": 1,
            },
        )
        if not created:
            mapping.times_used += 1
            mapping.save(update_fields=["times_used", "last_used"])
