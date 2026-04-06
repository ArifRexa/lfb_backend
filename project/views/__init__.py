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
from .task import TaskViewSet, ArchivedTaskViewSet, ClientWiseTaskViewSet, ProjectWiseTaskViewSet
from .section import SectionViewSet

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
    "ArchivedProjectViewSet",
    "ClientWiseTaskViewSet",
    "ProjectWiseTaskViewSet",
    # Task viewsets
    "TaskViewSet",
    "ArchivedTaskViewSet",
    # Section viewsets
    "SectionViewSet",
]
