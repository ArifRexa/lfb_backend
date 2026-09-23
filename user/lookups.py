"""Shared helpers for resolving well-known staff users and role-based assignees."""

from functools import wraps

from rest_framework.exceptions import ValidationError

from user.models import User


def raise_error_if_user_not_found(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        result = function(*args, **kwargs)
        if result is None:
            identifier = args[0] if args else kwargs.get("email", function.__name__)
            raise ValidationError(f"No active user found for {identifier}")
        return result

    return wrapper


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


@raise_error_if_user_not_found
def get_specific_user(email: str) -> User | None:
    return User.objects.filter(email=email, is_active=True).first()


def get_jacqueline_user() -> User | None:
    return get_specific_user("jacqueline@wearelfb.com")


def get_jana_user() -> User | None:
    return get_specific_user("jana@wearelfb.com")


def get_katie_user() -> User | None:
    return get_specific_user("katie@wearelfb.com")


def get_michael_user() -> User | None:
    return get_specific_user("michael@wearelfb.com")


def get_will_user() -> User | None:
    return get_specific_user("will@wearelfb.com")


def get_caroline_user() -> User | None:
    return get_specific_user("caroline@wearelfb.com")
