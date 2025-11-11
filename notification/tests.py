from django.contrib.auth import get_user_model
from django.template import Context
from django.test import TestCase

from notification.constants import NotificationTypeChoices
from notification.models import Notification, NotificationRecipient


class NotificationModelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.User = get_user_model()
        cls.user_one = cls.User.objects.create_user(
            username="user.one",
            email="user.one@example.com",
            password="testpass123",
            name="User One",
        )
        cls.user_two = cls.User.objects.create_user(
            username="user.two",
            email="user.two@example.com",
            password="testpass123",
            name="User Two",
        )
        cls.user_three = cls.User.objects.create_user(
            username="user.three",
            email="user.three@example.com",
            password="testpass123",
            name="User Three",
        )

    def _create_notification(self, recipients=None, **overrides):
        recipients = recipients or [self.user_one]
        payload = {
            "title": "Task Update",
            "message": "Details about the task",
            "recipients": recipients,
            "content_object": self.user_three,
            "notification_type": NotificationTypeChoices.OTHER,
        }
        payload.update(overrides)
        return Notification.add_notification(**payload)

    def test_add_notification_creates_notification_with_recipients(self):
        notification = self._create_notification(
            recipients=[self.user_one, self.user_two],
            message="Important update",
            notification_type=NotificationTypeChoices.PROJECT_CREATED,
        )

        self.assertEqual(Notification.objects.count(), 1)
        self.assertEqual(notification.notification_type, NotificationTypeChoices.PROJECT_CREATED)
        self.assertEqual(notification.message, "Important update")
        self.assertEqual(notification.content_object, self.user_three)
        self.assertSetEqual(
            set(notification.recipients.values_list("id", flat=True)),
            {self.user_one.id, self.user_two.id},
        )
        self.assertEqual(
            NotificationRecipient.objects.filter(notification=notification).count(), 2
        )

    def test_mark_as_read_updates_only_target_user(self):
        notification = self._create_notification(recipients=[self.user_one, self.user_two])

        updated = notification.mark_as_read(self.user_one)

        self.assertEqual(updated, 1)
        self.assertIsNotNone(
            NotificationRecipient.objects.get(notification=notification, user=self.user_one).read_at
        )
        self.assertIsNone(
            NotificationRecipient.objects.get(notification=notification, user=self.user_two).read_at
        )

    def test_mark_all_as_read_updates_every_notification_for_user(self):
        self._create_notification(recipients=[self.user_one])
        self._create_notification(recipients=[self.user_one, self.user_two])

        updated = Notification.mark_all_as_read(self.user_one)

        self.assertEqual(updated, 2)
        for record in NotificationRecipient.objects.filter(user=self.user_one):
            self.assertIsNotNone(record.read_at)
        self.assertIsNone(
            NotificationRecipient.objects.filter(user=self.user_two)
            .first()
            .read_at
        )

    def test_notification_recipient_mark_as_read_is_idempotent(self):
        notification = self._create_notification(recipients=[self.user_one])
        recipient = NotificationRecipient.objects.get(notification=notification, user=self.user_one)

        recipient.mark_as_read()
        first_read = recipient.read_at
        recipient.mark_as_read()
        recipient.refresh_from_db()

        self.assertEqual(first_read, recipient.read_at)

    def test_add_notification_for_type_renders_templates(self):
        Notification.add_notification_for_type(
            notification_type=NotificationTypeChoices.TASK_ASSIGNED,
            context=Context({"name": "User One"}),
            recipients=[self.user_one],
            content_object=self.user_two,
        )

        notification = Notification.objects.get(
            notification_type=NotificationTypeChoices.TASK_ASSIGNED
        )
        self.assertEqual(notification.title, "Hey, User One! New task assigned to you")
        self.assertEqual(notification.message, "")
        self.assertEqual(notification.recipients.count(), 1)
        self.assertEqual(notification.recipients.first(), self.user_one)

    def test_can_create_one_thousand_notifications(self):
        for index in range(1000):
            Notification.add_notification(
                title=f"Bulk Notification {index}",
                message="Bulk generation check",
                recipients=[self.user_one],
                content_object=self.user_two,
                notification_type=NotificationTypeChoices.OTHER,
            )

        self.assertEqual(Notification.objects.count(), 1000)
        self.assertEqual(NotificationRecipient.objects.count(), 1000)
