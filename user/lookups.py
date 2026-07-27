"""Shared helpers for resolving well-known staff users and role-based assignees."""

from user.models import User


def get_user_to_process_po_delivery() -> User | None:
    """Assignee for PO delivery-processing tasks.

    Warehouse staff are flagged with warehouse_process_po_delivery so signals
    can assign work without hardcoding a user email.
    """
    return User.objects.filter(
        is_active=True,
        additional_roles__warehouse_process_po_delivery=True,
    ).first()


def get_user_to_process_shipment() -> User | None:
    """Assignee for warehouse shipment-processing tasks.

    Warehouse staff are flagged with warehouse_process_shipment so signals
    can assign work without hardcoding a user email.
    """
    return User.objects.filter(
        is_active=True,
        additional_roles__warehouse_process_shipment=True,
    ).first()


def get_jacqueline_user() -> User | None:
    return User.objects.filter(email="jacqueline@wearelfb.com", is_active=True).first()


def get_jana_user() -> User | None:
    return User.objects.filter(email="jana@wearelfb.com", is_active=True).first()


def get_katie_user() -> User | None:
    return User.objects.filter(email="katie@wearelfb.com", is_active=True).first()
