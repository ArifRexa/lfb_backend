from bs4 import BeautifulSoup


def extract_mentions(html: str):
    """
    Extract user mentions from HTML content.

    Args:
        html (str): HTML string that may contain user mentions

    Returns:
        list: List of dictionaries containing mention data
              Each dict has 'id' (int) and 'name' (str) keys
    """
    soup = BeautifulSoup(html, "html.parser")

    mentions = []
    for el in soup.select(".mention-pill"):
        mentions.append(
            {
                "id": int(el.get("data-mention-id")),
                "name": el.get_text(strip=True).lstrip("@"),
            }
        )

    return mentions
