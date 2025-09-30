from django.db.models import TextChoices


class AssetTypeChoices(TextChoices):
    IMAGE = "image", "Image"
    DOCUMENT = "document", "Document"
    ARCHIVE = "archive", "Archive"
    FONT = "font", "Font"
    OTHER = "other", "Other"
