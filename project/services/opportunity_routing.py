"""Resolve the PM responsible for a completed opportunity intake."""

from project.constants import OpportunityTypeChoices
from user.lookups import get_caroline_user, get_jana_user


def resolve_opportunity_pm(opportunity_type):
    jana_types = {
        OpportunityTypeChoices.MERCHANDISE,
        OpportunityTypeChoices.RESTOCK,
        OpportunityTypeChoices.PRODUCTION,
    }
    if opportunity_type in jana_types:
        return get_jana_user()
    return get_caroline_user()
