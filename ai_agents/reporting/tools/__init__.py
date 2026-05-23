from .billing_tools import GetClientBillingTool, GetARAgingTool, GetMarginSummaryTool
from .operations_tools import (
    GetTaskThroughputTool,
    GetTimeLoggedTool,
    GetVendorLeadTimesTool,
    GetVendorSpendTool,
    GetClientCOHistoryTool,
    GetBillableTasksReportTool,
)
from .inventory_tools import GetInventoryStatusTool, GetStockMovementsTool

ORM_REPORTING_TOOLS = [
    GetClientBillingTool(),
    GetARAgingTool(),
    GetMarginSummaryTool(),
    GetTaskThroughputTool(),
    GetTimeLoggedTool(),
    GetVendorLeadTimesTool(),
    GetVendorSpendTool(),
    GetClientCOHistoryTool(),
    GetBillableTasksReportTool(),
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
    "GetVendorLeadTimesTool",
    "GetVendorSpendTool",
    "GetClientCOHistoryTool",
    "GetBillableTasksReportTool",
    "GetInventoryStatusTool",
    "GetStockMovementsTool",
]
