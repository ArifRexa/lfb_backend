from .billing_tools import GetClientBillingTool, GetARAgingTool, GetMarginSummaryTool
from ai_agents.tools.hours_tools import GetLoggedHoursTool

from .operations_tools import (
    GetTaskThroughputTool,
    GetTimeLoggedTool,
    GetVendorLeadTimesTool,
    GetVendorSpendTool,
    GetClientCOHistoryTool,
    GetBillableTasksReportTool,
    GetProjectTimeTrackingReportTool,
    GetShipmentReportTool,
)
from .inventory_tools import GetInventoryStatusTool, GetStockMovementsTool

ORM_REPORTING_TOOLS = [
    GetClientBillingTool(),
    GetARAgingTool(),
    GetMarginSummaryTool(),
    GetTaskThroughputTool(),
    GetTimeLoggedTool(),
    GetLoggedHoursTool(),
    GetVendorLeadTimesTool(),
    GetVendorSpendTool(),
    GetClientCOHistoryTool(),
    GetBillableTasksReportTool(),
    GetProjectTimeTrackingReportTool(),
    GetShipmentReportTool(),
    GetInventoryStatusTool(),
    GetStockMovementsTool(),
]

__all__ = [
    "ORM_REPORTING_TOOLS",
    "GetClientBillingTool",
    "GetARAgingTool",
    "GetMarginSummaryTool",
    "GetTaskThroughputTool",
    "GetTimeLoggedTool",
    "GetLoggedHoursTool",
    "GetVendorLeadTimesTool",
    "GetVendorSpendTool",
    "GetClientCOHistoryTool",
    "GetBillableTasksReportTool",
    "GetProjectTimeTrackingReportTool",
    "GetShipmentReportTool",
    "GetInventoryStatusTool",
    "GetStockMovementsTool",
]
