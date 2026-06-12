"""Service classes for the social app.

Kept thin and import-cheap so views and Celery tasks can import without
pulling in heavy SDKs at module load.
"""
