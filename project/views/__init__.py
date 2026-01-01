from .catalog import (
    DecorationMethodViewSet,
    MerchItemBrandSuggestionViewSet,
    MerchItemViewSet,
    WorkTypeViewSet,
)
from .project import MerchandiseOrderViewSet, ProjectProposalViewSet, ProjectViewSet
from .task import TaskViewSet, TaskArchiveViewSet

__all__ = [
    # Catalog viewsets
    "DecorationMethodViewSet",
    "MerchItemBrandSuggestionViewSet",
    "MerchItemViewSet",
    "WorkTypeViewSet",
    # Project viewsets
    "MerchandiseOrderViewSet",
    "ProjectProposalViewSet",
    "ProjectViewSet",
    # Task viewsets
    "TaskViewSet",
    "TaskArchiveViewSet",
]
