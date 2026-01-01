from .catalog import (
    DecorationMethodViewSet,
    MerchItemBrandSuggestionViewSet,
    MerchItemViewSet,
    WorkTypeViewSet,
)
from .project import (
    MerchandiseOrderViewSet,
    ProjectProposalViewSet,
    ProjectViewSet,
    ArchivedProjectViewSet,
)
from .task import TaskViewSet, ArchivedTaskViewSet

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
    "ArchivedTaskViewSet",
    "ArchivedProjectViewSet",
]
