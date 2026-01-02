from django.db.models import TextChoices


class UserRoleChoices(TextChoices):
    SUPER_ADMIN = "super_admin", "Super Admin"
    ADMIN = "admin", "Admin"
    OWNER = "owner", "Owner"
    # the format here is "designation"+"field of work"
    PROJECT_MANAGER = "manager_project", "Project Manager"
    DESIGN_LEAD = "lead_designer", "Design Lead"
    JR_DESIGNER = "jr_designer", "Jr. Designer"
    PRODUCTION_LEAD = "lead_production", "Production Lead"
    JR_PRODUCTION = "jr_production", "Jr. Production"
    PHOTOGRAPHER_LEAD = "lead_photographer", "Sr. Photographer"
    JR_PHOTOGRAPHER = "jr_photographer", "Jr. Photographer"
    WAREHOUSE = "warehouse", "Warehouse"
    OTHER = "other", "Other"
    CLIENT = "client", "Client"


class AccessHaltReasonChoices(TextChoices):
    APPLICATION_PENDING = "application_pending", "Application Pending"
    SUBSCRIPTION_EXPIRED = "subscription_expired", "Subscription Expired"
    BANNED = "banned", "Banned"


class ValueTypeChoices(TextChoices):
    PERCENTAGE = "percentage", "Percentage"
    AMOUNT = "amount", "Fixed Amount"
