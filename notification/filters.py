from django_filters import rest_framework as filters
from notification.models import Notification, NotificationRecipient


class NotificationFilterSet(filters.FilterSet):
    read_status = filters.ChoiceFilter(
        choices=[
            ('read', 'Read'),
            ('unread', 'Unread'),
            ('all', 'All'),
        ],
        method='filter_by_read_status',
        label='Read Status'
    )

    def filter_by_read_status(self, queryset, name, value):
        user = self.request.user
        if value == 'read':
            return queryset.filter(notification_recipients__user=user, notification_recipients__read_at__isnull=False).distinct()
        elif value == 'unread':
            return queryset.filter(notification_recipients__user=user, notification_recipients__read_at__isnull=True).distinct()
        else:
            return queryset.distinct()

    class Meta:
        model = Notification
        fields = ['read_status', 'notification_type']