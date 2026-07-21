"""
Billing Management Tools for AI Agents.

Provides tools for:
- Searching and viewing invoices
- Getting billable projects and items
- Viewing payable bills (vendor bills)
- Invoice payment tracking
- Billing summary statistics
"""

from typing import Any, Dict, Optional, Type
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from asgiref.sync import sync_to_async
from django.db.models import Q, Sum

from ai_agents.tools._scope import (
    client_must,
    client_owns,
    get_acting_user,
    is_client,
    require_capability,
    scope_queryset_for_user,
)


def _financials_denied() -> Optional[Dict[str, Any]]:
    """Gate CLIENT invoice/billing reads behind the financials capability."""
    denied = require_capability(
        "financials",
        friendly=(
            "Billing details are handled by someone else on your account. "
            "I can flag this for them if you want."
        ),
    )
    if not denied:
        return None
    return {"error": denied["error"], "redirect": denied.get("redirect")}


# =============================================================================
# SEARCH INVOICES
# =============================================================================


class SearchInvoicesInput(BaseModel):
    query: str = Field(default="", description="Search by invoice code, client name, or project name")
    status: Optional[str] = Field(default=None, description="Filter by status: draft, approved, sent, paid, cancelled, deposited")
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    project_id: Optional[int] = Field(default=None, description="Filter by project ID")
    limit: int = Field(default=10, description="Max results")


class SearchInvoicesTool(BaseTool):
    """Search invoices by code, client, project, or status. Read-only."""

    name: str = "search_invoices"
    description: str = """
    Search invoices by code, client name, project, or status.
    Returns list with key details and amounts.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchInvoicesInput

    def _run(self, query: str = "", status: Optional[str] = None, client_id: Optional[int] = None, project_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(query, status, client_id, project_id, min(limit, 30))

    async def _arun(self, query: str = "", status: Optional[str] = None, client_id: Optional[int] = None, project_id: Optional[int] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(query, status, client_id, project_id, min(limit, 30))

    def _search_sync(self, query: str, status: Optional[str], client_id: Optional[int], project_id: Optional[int], limit: int) -> Dict[str, Any]:
        from billing.models import Invoice

        denied = _financials_denied()
        if denied:
            return denied

        qs = Invoice.objects.select_related("client", "project").all()
        # Bill.client is the owner FK; scoping here limits a CLIENT to their
        # own invoices regardless of what client_id they try to pass in.
        qs = scope_queryset_for_user(qs, client_path="client")

        if query:
            qs = qs.filter(
                Q(code__icontains=query)
                | Q(client__name__icontains=query)
                | Q(project__name__icontains=query)
            )
        if status:
            qs = qs.filter(status=status)
        if client_id:
            qs = qs.filter(client_id=client_id)
        if project_id:
            qs = qs.filter(project_id=project_id)

        total = qs.count()
        results = []
        for inv in qs.annotate(amount_paid=Sum("payments__amount")).order_by("-bill_date")[:limit]:
            results.append({
                "id": inv.id,
                "code": inv.code,
                "client": inv.client.name if inv.client else None,
                "project": inv.project.name if inv.project else None,
                "status": inv.status,
                "total_amount": float(inv.total_amount),
                "amount_paid": float(inv.amount_paid or 0),
                "bill_date": str(inv.bill_date) if inv.bill_date else None,
                "due_date": str(inv.due_date) if inv.due_date else None,
            })

        if not results:
            return {"message": "No invoices found.", "count": 0}

        return {"total_matches": total, "showing": len(results), "invoices": results}


# =============================================================================
# GET INVOICE DETAILS
# =============================================================================


class GetInvoiceDetailsInput(BaseModel):
    invoice_identifier: str = Field(description="Invoice ID or code (e.g. INV-00001 or 1)")


class GetInvoiceDetailsTool(BaseTool):
    """Get full invoice details with all line items and payments. Read-only."""

    name: str = "get_invoice_details"
    description: str = """
    Get full invoice details including product lines, vendor service lines,
    additional fees, task lines, time tracking lines, payments, and totals.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetInvoiceDetailsInput

    def _run(self, invoice_identifier: str) -> Dict[str, Any]:
        return self._get_sync(invoice_identifier)

    async def _arun(self, invoice_identifier: str) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(invoice_identifier)

    def _get_sync(self, invoice_identifier: str) -> Dict[str, Any]:
        from billing.models import Invoice

        denied = _financials_denied()
        if denied:
            return denied

        inv = None
        if invoice_identifier.isdigit():
            inv = Invoice.objects.filter(id=int(invoice_identifier)).first()
        if not inv:
            inv = Invoice.objects.filter(code__iexact=invoice_identifier).first()
        if not inv:
            # Try partial code match
            inv = Invoice.objects.filter(code__icontains=invoice_identifier).first()
        if not inv:
            return {"error": f"Invoice not found: {invoice_identifier}"}
        # Ownership gate: CLIENTs only see their own invoices. Mirror the
        # "not found" message so they can't probe for invoice codes.
        if client_owns(inv, client_path="client"):
            return {"error": f"Invoice not found: {invoice_identifier}"}

        product_lines = []
        for pl in inv.product_lines.filter(parent__isnull=True).select_related("product"):
            sub_lines = []
            for sl in pl.sub_lines.select_related("product").all():
                sub_lines.append({
                    "product": sl.product.name if sl.product else None,
                    "quantity": sl.quantity,
                    "unit_price": float(sl.unit_price),
                    "unit_cost": float(sl.unit_cost),
                    "amount": float(sl.amount) if sl.amount else None,
                })
            product_lines.append({
                "product": pl.product.name if pl.product else None,
                "quantity": pl.quantity,
                "unit_price": float(pl.unit_price),
                "unit_cost": float(pl.unit_cost),
                "amount": float(pl.amount) if pl.amount else None,
                "is_taxable": pl.is_taxable,
                "sub_lines": sub_lines,
            })

        vendor_service_lines = []
        for vl in inv.vendor_service_lines.select_related("vendor_service").all():
            vendor_service_lines.append({
                "service": vl.vendor_service.name if vl.vendor_service else None,
                "description": vl.description,
                "rate": float(vl.rate),
                "quantity": vl.quantity,
                "amount": float(vl.amount),
            })

        additional_fee_lines = []
        for af in inv.additional_fee_lines.all():
            additional_fee_lines.append({
                "name": af.name,
                "description": af.description,
                "quantity": af.quantity,
                "unit_price": float(af.unit_price),
                "amount": float(af.amount) if af.amount else None,
            })

        task_lines = []
        for tl in inv.task_lines.select_related("task").all():
            task_lines.append({
                "task": tl.task.name if tl.task else None,
                "description": tl.description,
                "elapsed_hour": tl.elapsed_hour,
                "hourly_rate": float(tl.hourly_rate),
                "amount": float(tl.amount) if tl.amount else None,
                "is_taxable": tl.is_taxable,
            })

        project_tracker_lines = []
        for ptl in inv.project_tracker_lines.select_related("project").all():
            project_tracker_lines.append({
                "project": ptl.project.name if ptl.project else None,
                "elapsed_hour": ptl.elapsed_hour,
                "hourly_rate": float(ptl.hourly_rate),
                "amount": float(ptl.amount) if ptl.amount else None,
            })

        payments = []
        total_paid = 0
        for pay in inv.payments.all():
            payments.append({
                "id": pay.id,
                "amount": float(pay.amount),
                "created_at": str(pay.created_at),
            })
            total_paid += float(pay.amount)

        return {
            "id": inv.id,
            "code": inv.code,
            "client": {"id": inv.client_id, "name": inv.client.name} if inv.client else None,
            "project": {"id": inv.project_id, "name": inv.project.name} if inv.project else None,
            "status": inv.status,
            "bill_date": str(inv.bill_date) if inv.bill_date else None,
            "due_date": str(inv.due_date) if inv.due_date else None,
            "subtotal": float(inv.subtotal),
            "tax_type": inv.tax_type,
            "tax_value": float(inv.tax_value),
            "tax_total": float(inv.tax_total),
            "discount_type": inv.discount_type,
            "discount_value": float(inv.discount_value),
            "discount_total": float(inv.discount_total),
            "total_amount": float(inv.total_amount),
            "amount_paid": total_paid,
            "balance_due": float(inv.total_amount) - total_paid,
            "notes": inv.notes or None,
            "product_lines": product_lines,
            "vendor_service_lines": vendor_service_lines,
            "additional_fee_lines": additional_fee_lines,
            "task_lines": task_lines,
            "project_tracker_lines": project_tracker_lines,
            "payments": payments,
        }


# =============================================================================
# GET BILLABLE PROJECTS
# =============================================================================


class GetBillableProjectsInput(BaseModel):
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")
    limit: int = Field(default=20, description="Max results")


class GetBillableProjectsTool(BaseTool):
    """List projects that are ready for billing. Read-only."""

    name: str = "get_billable_projects"
    description: str = """
    List projects ready for billing.
    Shows billing type (retainer/adhoc/proposal), billable amount, and latest invoice.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetBillableProjectsInput

    def _run(self, client_id: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
        return self._get_sync(client_id, min(limit, 50))

    async def _arun(self, client_id: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(client_id, min(limit, 50))

    def _get_sync(self, client_id: Optional[int], limit: int) -> Dict[str, Any]:
        from project.models import Project
        from project.constants import ProjectStatusChoices
        from django.db.models import Q

        qs = Project.objects.select_related("client", "proposal").filter(
            ~Q(client__isnull=True)
        )
        qs = scope_queryset_for_user(qs, client_path="client")
        if client_id:
            qs = qs.filter(client_id=client_id)

        # Only projects with billing type or billable status
        qs = qs.filter(
            Q(status=ProjectStatusChoices.BILLABLE)
            | Q(status=ProjectStatusChoices.BILLED)
            | Q(status=ProjectStatusChoices.COMPLETED)
        )

        results = []
        for project in qs.order_by("-created_at")[:limit]:
            billing_type = project.billing_type or (project.client.billing_type if hasattr(project.client, "billing_type") else "")
            results.append({
                "id": project.id,
                "code": project.code,
                "name": project.name,
                "client": project.client.name if project.client else None,
                "status": project.status,
                "billing_type": billing_type or None,
                "billing_amount": float(project.billing_amount) if project.billing_amount else None,
                "hourly_rate": float(project.hourly_rate) if project.hourly_rate else None,
            })

        if not results:
            return {"message": "No billable projects found.", "count": 0}

        return {"count": len(results), "billable_projects": results}


# =============================================================================
# SEARCH PAYABLE BILLS
# =============================================================================


class SearchPayableBillsInput(BaseModel):
    status: Optional[str] = Field(default=None, description="Filter by status: pending, approved, paid")
    limit: int = Field(default=10, description="Max results")


class SearchPayableBillsTool(BaseTool):
    """Search vendor payable bills by status. Read-only."""

    name: str = "search_payable_bills"
    description: str = """
    Search vendor payable bills (bills we owe to vendors).
    Filter by status: pending, approved, paid.
    Read-only.
    """
    args_schema: Type[BaseModel] = SearchPayableBillsInput

    def _run(self, status: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return self._search_sync(status, min(limit, 30))

    async def _arun(self, status: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
        return await sync_to_async(self._search_sync)(status, min(limit, 30))

    def _search_sync(self, status: Optional[str], limit: int) -> Dict[str, Any]:
        from billing.models import PayableBill

        # Payable bills are vendor invoices (what LFB owes vendors) — never
        # a CLIENT's concern. Block entirely.
        acting = get_acting_user()
        if is_client(acting):
            return {
                "message": "Vendor bills aren't available from your portal.",
                "count": 0,
            }

        qs = PayableBill.objects.all()
        if status:
            qs = qs.filter(status=status)

        total = qs.count()
        results = []
        for pb in qs.order_by("-bill_date")[:limit]:
            results.append({
                "id": pb.id,
                "code": pb.code or None,
                "name": pb.name,
                "status": pb.status,
                "subtotal": float(pb.subtotal),
                "total_amount": float(pb.total_amount) if pb.total_amount else None,
                "bill_date": str(pb.bill_date) if pb.bill_date else None,
                "due_date": str(pb.due_date) if pb.due_date else None,
                "is_recurring": pb.is_recurring,
            })

        if not results:
            return {"message": "No payable bills found.", "count": 0}

        return {"total_matches": total, "showing": len(results), "payable_bills": results}


# =============================================================================
# GET INVOICE PAYMENTS
# =============================================================================


class GetInvoicePaymentsInput(BaseModel):
    invoice_id: int = Field(description="Invoice ID")


class GetInvoicePaymentsTool(BaseTool):
    """List payments recorded against an invoice. Read-only."""

    name: str = "get_invoice_payments"
    description: str = """
    List all payments recorded for a specific invoice.
    Shows payment amounts and dates.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetInvoicePaymentsInput

    def _run(self, invoice_id: int) -> Dict[str, Any]:
        return self._get_sync(invoice_id)

    async def _arun(self, invoice_id: int) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(invoice_id)

    def _get_sync(self, invoice_id: int) -> Dict[str, Any]:
        from billing.models import Invoice, InvoicePayment

        denied = _financials_denied()
        if denied:
            return denied

        try:
            invoice = Invoice.objects.get(id=invoice_id)
        except Invoice.DoesNotExist:
            return {"error": f"Invoice {invoice_id} not found"}
        if client_owns(invoice, client_path="client"):
            return {"error": f"Invoice {invoice_id} not found"}

        payments = []
        total_paid = 0
        for pay in InvoicePayment.objects.filter(invoice=invoice).order_by("-created_at"):
            payments.append({
                "id": pay.id,
                "amount": float(pay.amount),
                "qbo_id": pay.qbo_id or None,
                "created_at": str(pay.created_at),
            })
            total_paid += float(pay.amount)

        return {
            "invoice_id": invoice.id,
            "invoice_code": invoice.code,
            "total_amount": float(invoice.total_amount),
            "total_paid": total_paid,
            "balance_due": float(invoice.total_amount) - total_paid,
            "payment_count": len(payments),
            "payments": payments,
        }


# =============================================================================
# GET BILLING SUMMARY
# =============================================================================


class GetBillingSummaryInput(BaseModel):
    client_id: Optional[int] = Field(default=None, description="Filter by client ID")


class GetBillingSummaryTool(BaseTool):
    """Get billing summary stats: total invoiced, paid, outstanding. Read-only."""

    name: str = "get_billing_summary"
    description: str = """
    Get billing summary: total invoiced, total paid, outstanding balance, overdue count.
    Optionally filter by client.
    Read-only.
    """
    args_schema: Type[BaseModel] = GetBillingSummaryInput

    def _run(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return self._get_sync(client_id)

    async def _arun(self, client_id: Optional[int] = None) -> Dict[str, Any]:
        return await sync_to_async(self._get_sync)(client_id)

    def _get_sync(self, client_id: Optional[int]) -> Dict[str, Any]:
        from billing.models import Invoice
        from billing.constants import BillStatusChoices
        from django.utils import timezone

        denied = _financials_denied()
        if denied:
            return denied

        qs = Invoice.objects.all()
        qs = scope_queryset_for_user(qs, client_path="client")
        if client_id:
            qs = qs.filter(client_id=client_id)

        total_invoiced = qs.aggregate(t=Sum("total_amount"))["t"] or 0
        total_paid = qs.filter(status=BillStatusChoices.PAID).aggregate(t=Sum("total_amount"))["t"] or 0

        total_payments = qs.aggregate(t=Sum("payments__amount"))["t"] or 0

        # Outstanding = not fully paid
        outstanding_qs = qs.exclude(status__in=[BillStatusChoices.PAID, BillStatusChoices.CANCELLED])
        outstanding_amount = outstanding_qs.aggregate(t=Sum("total_amount"))["t"] or 0
        outstanding_count = outstanding_qs.count()

        # Overdue = past due_date and not paid
        today = timezone.now().date()
        overdue_qs = outstanding_qs.filter(due_date__lt=today)
        overdue_count = overdue_qs.count()
        overdue_amount = overdue_qs.aggregate(t=Sum("total_amount"))["t"] or 0

        return {
            "total_invoiced": float(total_invoiced),
            "total_paid": float(total_paid),
            "total_payments_received": float(total_payments),
            "outstanding_amount": float(outstanding_amount),
            "outstanding_count": outstanding_count,
            "overdue_amount": float(overdue_amount),
            "overdue_count": overdue_count,
            "invoice_count": qs.count(),
        }
