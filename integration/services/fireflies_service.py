"""
Fireflies.ai integration service for fetching meeting transcripts.
"""

import hmac
import hashlib
import logging
import requests
from datetime import datetime
from typing import Optional
from django.conf import settings

logger = logging.getLogger(__name__)


class FirefliesService:
    """
    Service for interacting with Fireflies.ai API.
    Handles webhook verification and transcript fetching.
    """

    BASE_URL = "https://api.fireflies.ai/graphql"

    @classmethod
    def get_api_key(cls) -> Optional[str]:
        """Get Fireflies API key from settings."""
        return getattr(settings, "FIREFLIES_API_KEY", None)

    @classmethod
    def get_webhook_secret(cls) -> Optional[str]:
        """Get Fireflies webhook secret from settings."""
        return getattr(settings, "FIREFLIES_WEBHOOK_SECRET", None)

    @classmethod
    def verify_signature(cls, payload: bytes, signature: str) -> bool:
        """
        Verify webhook signature from Fireflies.

        Args:
            payload: Raw request body
            signature: Value from x-hub-signature header

        Returns:
            True if signature is valid
        """
        secret = cls.get_webhook_secret()
        if not secret:
            logger.warning("Fireflies webhook secret not configured")
            return True

        if not signature:
            logger.warning("No signature provided in webhook request")
            return False

        expected_signature = hmac.new(
            secret.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()

        return hmac.compare_digest(f"sha256={expected_signature}", signature)

    @classmethod
    def fetch_transcript(cls, meeting_id: str) -> Optional[dict]:
        """
        Fetch transcript details from Fireflies API.

        Args:
            meeting_id: Fireflies meeting/transcript ID

        Returns:
            Transcript data dict or None on error
        """
        api_key = cls.get_api_key()
        if not api_key:
            logger.error("Fireflies API key not configured")
            return None

        query = """
        query GetTranscript($id: String!) {
            transcript(id: $id) {
                id
                title
                date
                meeting_link
                duration
                transcript_url
                host_email
                organizer_email
                participants
                speakers {
                    id
                    name
                }
                sentences {
                    index
                    speaker_name
                    text
                    start_time
                    end_time
                }
                summary {
                    action_items
                    overview
                    short_summary
                    topics_discussed
                    keywords
                }
            }
        }
        """

        variables = {"id": meeting_id}

        try:
            logger.info(f"Calling Fireflies API for meeting_id={meeting_id}")

            response = requests.post(
                cls.BASE_URL,
                json={"query": query, "variables": variables},
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                timeout=30,
            )

            logger.info(f"Fireflies API response status: {response.status_code}")

            if response.status_code != 200:
                logger.error(
                    f"Fireflies API error: {response.status_code} - {response.text}"
                )
                return None

            data = response.json()
            logger.info(f"Fireflies API response data keys: {data.keys()}")

            if "errors" in data:
                logger.error(f"Fireflies GraphQL errors: {data['errors']}")
                return None

            transcript = data.get("data", {}).get("transcript")
            if not transcript:
                logger.warning(f"No transcript found for meeting_id={meeting_id}")
                return None

            logger.info(
                f"Transcript fetched: title={transcript.get('title')}, "
                f"transcript_url={transcript.get('transcript_url')}"
            )

            return transcript

        except requests.RequestException as e:
            logger.error(f"Failed to fetch Fireflies transcript: {e}")
            return None

    @classmethod
    def parse_transcript_data(cls, transcript: dict) -> dict:
        """
        Parse Fireflies transcript response into structured data.

        Args:
            transcript: Raw transcript from Fireflies API

        Returns:
            Parsed dict with meeting data
        """
        participants = transcript.get("participants", [])
        speakers = transcript.get("speakers", [])
        sentences = transcript.get("sentences", [])
        summary = transcript.get("summary") or {}

        participant_list = []
        for p in participants:
            if isinstance(p, str):
                participant_list.append({"email": p, "name": None})
            else:
                participant_list.append(
                    {"name": p.get("name"), "email": p.get("email")}
                )

        speaker_list = []
        for s in speakers:
            speaker_list.append({"id": s.get("id"), "name": s.get("name")})

        transcript_text = ""
        for sentence in sentences:
            speaker = sentence.get("speaker_name", "Unknown")
            text = sentence.get("text", "")
            if text:
                transcript_text += f"{speaker}: {text}\n"

        action_items = summary.get("action_items", [])
        if isinstance(action_items, str):
            action_items = [action_items] if action_items else []
        if not action_items:
            action_items = []

        topics = summary.get("topics_discussed", [])
        if isinstance(topics, str):
            topics = [topics] if topics else []
        if not topics:
            topics = []

        meeting_date = transcript.get("date")
        if meeting_date:
            if isinstance(meeting_date, str):
                if meeting_date.isdigit():
                    meeting_date = datetime.fromtimestamp(int(meeting_date) / 1000)
                else:
                    try:
                        meeting_date = datetime.fromisoformat(meeting_date)
                    except:
                        meeting_date = None
            elif isinstance(meeting_date, (int, float)):
                meeting_date = datetime.fromtimestamp(meeting_date / 1000)

        sentence_rows = [
            {
                "speaker_name": sentence.get("speaker_name"),
                "text": sentence.get("text") or "",
                "start_time": sentence.get("start_time"),
                "end_time": sentence.get("end_time"),
            }
            for sentence in sentences
            if isinstance(sentence, dict)
        ]

        return {
            "fireflies_id": transcript.get("id"),
            "title": transcript.get("title"),
            "meeting_date": meeting_date,
            "meeting_url": transcript.get("meeting_link"),
            "duration_minutes": transcript.get("duration"),
            "transcript_text": transcript_text,
            "transcript_json": {
                "transcript_url": transcript.get("transcript_url"),
                "sentences_count": len(sentence_rows),
                "sentences": sentence_rows,
            },
            "summary": summary.get("overview") or summary.get("short_summary"),
            "action_items": action_items,
            "questions": [],
            "topics": topics,
            "participants": participant_list,
            "organizer_email": transcript.get("organizer_email"),
            "recording_url": None,
        }


__all__ = ["FirefliesService"]
