from django.db.models import TextChoices


class UserRoleChoices(TextChoices):
    SUPER_ADMIN = "super_admin", "Super Admin"
    ADMIN = "admin", "Admin"
    OWNER = "owner", "Owner"
    # the format here is "designation"+"field of work"
    PRODUCT_MANAGER = "manager_product", "Product Manager"
    DESIGN_LEAD = "lead_designer", "Design Lead"
    JR_DESIGNER = "jr_designer", "Junior Designer"
    PRODUCTION_LEAD = "lead_production", "Production Lead"
    JR_PRODUCTION = "jr_production", "Junior Production"
    CLIENT = "client", "Client"


class AccessHaltReasonChoices(TextChoices):
    APPLICATION_PENDING = "application_pending", "Application Pending"
    SUBSCRIPTION_EXPIRED = "subscription_expired", "Subscription Expired"
    BANNED = "banned", "Banned"
