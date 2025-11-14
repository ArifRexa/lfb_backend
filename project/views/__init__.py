from .catalog import (
    DecorationMethodViewSet,
    DeliveryMethodViewSet,
    MerchItemViewSet,
    WorkTypeViewSet,
)
from .project import (
    MerchandiseOrderViewSet,
    ProjectProposalViewSet,
    ProjectViewSet,
)
from .task import TaskViewSet

__all__ = [
    # Catalog viewsets
    "DecorationMethodViewSet",
    "DeliveryMethodViewSet",
    "MerchItemViewSet",
    "WorkTypeViewSet",
    # Project viewsets
    "MerchandiseOrderViewSet",
    "ProjectProposalViewSet",
    "ProjectViewSet",
    # Task viewsets
    "TaskViewSet",
]
