from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

class RealtimeService:
    """
    Service class for publishing real time events to Channels groups.
    """

    @staticmethod
    def publish(event, data):
        channel_layer = get_channel_layer()
        async_to_sync(channel_layer.group_send)(
            f"tasks",
            {
                "type": "broadcast_message",
                "data": {
                    "event": event,
                    "data": data,
                },
            },
        )