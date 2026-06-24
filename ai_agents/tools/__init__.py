"""
Reusable LangChain tools for AI agents.

These tools provide agents with capabilities to interact with the Django application:
- CRUD operations on models (Projects, Tasks, etc.)
- API calls to external services (Slack, etc.)
- Data retrieval and analysis
- Document and file analysis (images, PDFs, text, fonts)
- Project and task management (search, stats, queries)
"""

from .project_tools import (
    GetActiveProjectsTool,
    GetProjectDetailsTool,
    GetProjectTasksTool,
    UpdateProjectStatusTool,
    CreateProjectTool,
)
from .task_tools import (
    CreateTaskTool,
    UpdateTaskTool,
    DeleteTaskTool,
    GetTaskDetailsTool,
    UpdateTaskStatusTool,
    AssignTaskTool,
    ToggleTaskTimerTool,
    AddTaskCommentTool,
    GetTaskTimerStatusTool,
    SearchTasksTool,
    GetTasksByProjectTool,
    GetTaskStatsTool,
    GetPendingTasksTool,
    GetOverdueTasksTool,
)
from .task_routing_tools import (
    CheckTeamAvailabilityTool,
)
from .slack_tools import (
    GetSlackMessagesTool,
    SendSlackMessageTool,
)
from .document_tools import (
    AnalyzeImageTool,
    ExtractPDFTextTool,
    ExtractDocumentTextTool,
    AnalyzeFontTool,
    ExtractMetadataTool,
)
from .catalog_tools import (
    GetWorkTypesTool,
    GetMerchItemsTool,
    GetDecorationMethodsTool,
    GetDeliveryMethodsTool,
)
from .client_inventory_tools import GetClientInventoryTool
from .client_portal_tools import GetTaskProgressTool, GetRecentActivityTool
from .client_write_tools import (
    ClientApproveQuoteTool,
    ClientApproveProposalTool,
    RequestRevisionTool,
)
from .fireflies_tools import (
    SearchFirefliesMeetingsTool,
    GetFirefliesMeetingDetailsTool,
    GetFirefliesStatisticsTool,
    FindMeetingsByParticipantTool,
    GetTodaysFirefliesMeetingsTool,
)
from .inventory_tools import (
    SearchProductsTool,
)
from .badge_tools import (
    GetBadgesTool,
    GetBadgeCountTool,
    GetBadgeOptionsTool,
    CreateBadgeTool,
    ResolveBadgeTool,
    ApplyBadgeOptionTool,
)
from .badge_extensions import (
    GetBlockingBadgesTool,
    GetBravoHelpBadgesTool,
    EscalateBadgeTool,
    ResolveBadgesBulkTool,
    ReassignBadgeOwnerTool,
)
from .inventory_extensions import (
    CreateInventoryProductTool,
    UpdateProductPricingTool,
    UpdateProductReorderThresholdTool,
    UpdateProductIsActiveTool,
    CreateInventoryLocationTool,
    UpdateLocationIsActiveTool,
    UpdateLocationOrderingTool,
)
from .order_tools import (
    CreateSalesOrderTool,
    AddOrderItemTool,
    SearchOrdersTool,
    GetOrderDetailsTool,
    UpdateOrderStatusTool,
    GetOrderStatsTool,
    GetCustomerOrderTaskTool,
    CreateTaskFromCustomerOrderTool,
)
from .client_tools import (
    SearchClientsTool,
    GetClientDetailsTool,
    UpdateClientTool,
    GetClientOrdersTool,
    GetClientStatsTool,
    CreateClientTool,
)
from .product_order_tools import (
    SearchProductTool,
    CreateProductTool,
    CreateSalesOrderTool as CreateSalesOrderToolV2,
    AddOrderItemTool as AddOrderItemToolV2,
)
from .smart_search_tool import SmartSearchTool
from .onboarding_tools import (
    GetOnboardingStatusTool,
    CompleteOnboardingStepTool,
)
from .email_tools import (
    SearchEmailsTool,
    GetEmailDetailTool,
    GetEmailThreadTool,
    SearchEmailAttachmentsTool,
    GetEmailsByProjectTool,
    GetEmailsByClientTool,
    GetAttachmentContentTool,
    PrepareProjectFromEmailTool,
    LinkSenderToClientTool,
    LinkSenderToProjectTool,
    SearchProjectEmailsTool,
)
from .memory_tools import (
    RememberPreferenceTool,
    GetRecentEmailsTool,
)
from .opportunity_tools import (
    CreateOpportunityTool,
    SearchOpportunitiesTool,
    GetOpportunityDetailsTool,
    QualifyOpportunityTool,
    UpdateOpportunityTool,
    ConvertToProposalTool,
    ConvertToProjectTool,
)
from .proposal_tools import (
    GetProposalDetailsTool,
    CreateProposalVersionTool,
    CompareVersionsTool,
    DuplicateProposalTool,
    CheckProposalReadinessTool,
    RouteForReviewTool,
    ApproveProposalTool,
    RejectProposalTool,
    GetPricingReferencesTool,
)
from .project_management_tools import (
    SearchProjectsTool,
    SearchProjectByCodeTool,
    GetProjectDetailsByIdTool,
    GetProjectStatsTool,
    GetClientProjectsTool,
    UpdateProjectCodeTool,
    GetProjectTimeTrackingTool,
    GetClientTimeTrackingTool,
    GetBillableTasksTool,
    GetTaskBillableStatusTool,
)
from ai_agents.vault.tools import (
    VaultSearchTool,
    VaultReadNoteTool,
    VaultBacklinksTool,
    VaultListByTagTool,
    VaultListRecentTool,
)
from .project_task_extensions import (
    UpdateProjectHourlyRateTool,
    AddProjectAssigneeTool,
    RemoveProjectAssigneeTool,
    UpdateProjectBillingConfigTool,
    CreateProjectProposalTool,
    AddProjectMerchItemTool,
    UpdateTaskProductionStageTool,
    GetProductionStageByPurchaseOrderTool,
    UpdateTaskPurchaseOrderTool,
    UpdateTaskShipmentTool,
    UpdateTaskBillingTool,
    UpdateTaskCustomerOrderTool,
    UpdateTaskSectionTool,
    UpdateTaskIsBillableTool,
    UpdateTaskIsTimerBillableTool,
)
# Client Portal Phase 3 — reorder, design feedback, timeline, export
from .reorder_tools import ReorderPastOrderTool
from .design_feedback_tools import SubmitDesignFeedbackTool
from .timeline_tools import GetProjectTimelineTool
from .export_tools import ExportProjectSummaryTool
from .project_tools import BrowseLFBPortfolioTool
# Conversational task planner tools
from .task_planner_tools import (
    PrepareTaskPlanTool,
    SetTaskPlanTasksTool,
    CommitNextDraftTaskTool,
    SkipDraftTaskTool,
    GetTaskPlanStatusTool,
)
# Internal chat history (Owner / PM / Admin reading other users' Bravo chats)
from .chat_history_tools import (
    GetUserChatSessionsTool,
    GetChatSessionMessagesTool,
)
# Address management tools
from .address_tools import (
    SearchAddressesTool,
    GetAddressDetailsTool,
    CreateAddressTool,
    UpdateAddressTool,
)
# Shipment tools
from .shipment_tools import (
    ResolveShipmentContextTool,
    CreateShipmentTool,
    SearchShipmentsTool,
    GetShipmentDetailsTool,
    GetDelayedShipmentsTool,
    GetShipmentSummaryTool,
    UpdateShipmentTool,
)
# Quote management tools
from .quote_tools import (
    SearchQuotesTool,
    GetQuoteDetailsTool,
    CreateQuoteTool,
    UpdateQuoteTool,
    AddQuoteLineItemTool,
    SendQuoteToClientTool,
    ApproveQuoteTool,
    RejectQuoteTool,
    RequestQuoteRevisionTool,
    ConvertQuoteToOrderTool,
    DeleteQuoteTool,
)
# Quote management tools
from .quote_tools import (
    SearchQuotesTool,
    GetQuoteDetailsTool,
    CreateQuoteTool,
    UpdateQuoteTool,
    AddQuoteLineItemTool,
    SendQuoteToClientTool,
    ApproveQuoteTool,
    RejectQuoteTool,
    RequestQuoteRevisionTool,
    ConvertQuoteToOrderTool,
    DeleteQuoteTool,
)

# Quoting proposal content tools (read/update html_design + json_design)
from .quoting_proposal_content_tools import (
    GetQuotingProposalContentTool,
    UpdateQuotingProposalContentTool,
)


__all__ = [
    # Project tools
    "GetActiveProjectsTool",
    "GetProjectDetailsTool",
    "GetProjectTasksTool",
    "UpdateProjectStatusTool",
    "CreateProjectTool",
    # Task tools
    "CreateTaskTool",
    "UpdateTaskTool",
    "DeleteTaskTool",
    "GetTaskDetailsTool",
    "UpdateTaskStatusTool",
    "AssignTaskTool",
    "ToggleTaskTimerTool",
    "AddTaskCommentTool",
    "GetTaskTimerStatusTool",
    "SearchTasksTool",
    "GetTasksByProjectTool",
    "GetTaskStatsTool",
    "GetPendingTasksTool",
    "GetOverdueTasksTool",
    "CheckTeamAvailabilityTool",
    # Slack tools
    "GetSlackMessagesTool",
    "SendSlackMessageTool",
    # Document analysis tools
    "AnalyzeImageTool",
    "ExtractPDFTextTool",
    "ExtractDocumentTextTool",
    "AnalyzeFontTool",
    "ExtractMetadataTool",
    # Catalog tools
    "GetWorkTypesTool",
    "GetMerchItemsTool",
    "GetDecorationMethodsTool",
    "GetDeliveryMethodsTool",
    # Inventory tools
    "SearchProductsTool",
    "CreateInventoryProductTool",
    "UpdateProductPricingTool",
    "UpdateProductReorderThresholdTool",
    "UpdateProductIsActiveTool",
    "CreateInventoryLocationTool",
    "UpdateLocationIsActiveTool",
    "UpdateLocationOrderingTool",
    # Badge tools
    "GetBadgesTool",
    "GetBadgeCountTool",
    "GetBadgeOptionsTool",
    "CreateBadgeTool",
    "ResolveBadgeTool",
    "ApplyBadgeOptionTool",
    "GetBlockingBadgesTool",
    "GetBravoHelpBadgesTool",
    "EscalateBadgeTool",
    "ResolveBadgesBulkTool",
    "ReassignBadgeOwnerTool",
    # Order tools
    "CreateSalesOrderTool",
    "AddOrderItemTool",
    "SearchOrdersTool",
    "GetOrderDetailsTool",
    "UpdateOrderStatusTool",
    "GetOrderStatsTool",
    # Client tools
    "SearchClientsTool",
    "GetClientDetailsTool",
    "UpdateClientTool",
    "GetClientOrdersTool",
    "GetClientStatsTool",
    "CreateClientTool",
    # Product Order tools (for project-to-order generation)
    "SearchProductTool",
    "CreateProductTool",
    "CreateSalesOrderToolV2",
    "AddOrderItemToolV2",
    # Smart search
    "SmartSearchTool",
    # Onboarding (WF16)
    "GetOnboardingStatusTool",
    "CompleteOnboardingStepTool",
    # Project Management tools (search, stats, queries)
    "SearchProjectsTool",
    "SearchProjectByCodeTool",
    "GetProjectDetailsByIdTool",
    "GetProjectStatsTool",
    "GetClientProjectsTool",
    "UpdateProjectCodeTool",
    "GetProjectTimeTrackingTool",
    "GetClientTimeTrackingTool",
    "GetBillableTasksTool",
    "GetTaskBillableStatusTool",
    # Project/Task extension tools
    "UpdateProjectHourlyRateTool",
    "AddProjectAssigneeTool",
    "RemoveProjectAssigneeTool",
    "UpdateProjectBillingConfigTool",
    "CreateProjectProposalTool",
    "AddProjectMerchItemTool",
    "UpdateTaskProductionStageTool",
    "GetProductionStageByPurchaseOrderTool",
    "UpdateTaskPurchaseOrderTool",
    "UpdateTaskShipmentTool",
    "UpdateTaskBillingTool",
    "UpdateTaskSectionTool",
    "UpdateTaskIsBillableTool",
    "UpdateTaskIsTimerBillableTool",
    # Email tools
    "SearchEmailsTool",
    "GetEmailDetailTool",
    "GetEmailThreadTool",
    "SearchEmailAttachmentsTool",
    "GetEmailsByProjectTool",
    "GetEmailsByClientTool",
    "GetAttachmentContentTool",
    "PrepareProjectFromEmailTool",
    "LinkSenderToClientTool",
    "LinkSenderToProjectTool",
    "SearchProjectEmailsTool",
    # Memory tools
    "RememberPreferenceTool",
    "GetRecentEmailsTool",
    # Opportunity tools
    "CreateOpportunityTool",
    "SearchOpportunitiesTool",
    "GetOpportunityDetailsTool",
    "QualifyOpportunityTool",
    "UpdateOpportunityTool",
    "ConvertToProposalTool",
    "ConvertToProjectTool",
    # Proposal tools
    "GetProposalDetailsTool",
    "CreateProposalVersionTool",
    "CompareVersionsTool",
    "DuplicateProposalTool",
    "CheckProposalReadinessTool",
    "RouteForReviewTool",
    "ApproveProposalTool",
    "RejectProposalTool",
    "GetPricingReferencesTool",
    # Fireflies tools
    "SearchFirefliesMeetingsTool",
    "GetFirefliesMeetingDetailsTool",
    "GetFirefliesStatisticsTool",
    "FindMeetingsByParticipantTool",
    "GetTodaysFirefliesMeetingsTool",
    # Vault tools (universal — available to every agent)
    "VaultSearchTool",
    "VaultReadNoteTool",
    "VaultBacklinksTool",
    "VaultListByTagTool",
    "VaultListRecentTool",
    # Client Portal Phase 3 — reorder / design feedback / timeline / export
    "ReorderPastOrderTool",
    "SubmitDesignFeedbackTool",
    "GetProjectTimelineTool",
    "ExportProjectSummaryTool",
    # Conversational task planner
    "PrepareTaskPlanTool",
    "SetTaskPlanTasksTool",
    "CommitNextDraftTaskTool",
    "SkipDraftTaskTool",
    "GetTaskPlanStatusTool",
    # Chat history (internal staff reading other users' chats)
    "GetUserChatSessionsTool",
    "GetChatSessionMessagesTool",
    # Address management
    "SearchAddressesTool",
    "GetAddressDetailsTool",
    "CreateAddressTool",
    "UpdateAddressTool",
    # Shipment tools
    "ResolveShipmentContextTool",
    "CreateShipmentTool",
    "SearchShipmentsTool",
    "GetShipmentDetailsTool",
    "GetDelayedShipmentsTool",
    "GetShipmentSummaryTool",
    "UpdateShipmentTool",
    # Quote tools
    "SearchQuotesTool",
    "GetQuoteDetailsTool",
    "CreateQuoteTool",
    "UpdateQuoteTool",
    "AddQuoteLineItemTool",
    "SendQuoteToClientTool",
    "ApproveQuoteTool",
    "RejectQuoteTool",
    "RequestQuoteRevisionTool",
    "ConvertQuoteToOrderTool",
    "DeleteQuoteTool",
    # Quoting proposal content tools
    "GetQuotingProposalContentTool",
    "UpdateQuotingProposalContentTool",
]
