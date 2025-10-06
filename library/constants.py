from django.db.models import TextChoices


class FileTypeChoices(TextChoices):
    IMAGE = "image", "Image"
    DOCUMENT = "document", "Document"
    ARCHIVE = "archive", "Archive"
    FONT = "font", "Font"
    OTHER = "other", "Other"


class AssetTypeChoices(TextChoices):
    DESIGN = "design", "Design"
    PROJECT_REQUIREMENT = "project_requirement", "Project Requirement"
    LEARNING = "learning", "Learning"
