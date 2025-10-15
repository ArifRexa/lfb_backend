import re
from html import unescape


def clean_html(text: str) -> str:
    """
    Remove HTML tags and convert HTML to plain text.
    """
    if not text:
        return ""
    # Unescape HTML entities
    text = unescape(text)
    # Remove HTML tags
    text = re.sub(r'<[^>]+>', '', text)
    # Clean up extra whitespace
    text = re.sub(r'\s+', ' ', text).strip()
    return text
