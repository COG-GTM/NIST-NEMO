from datetime import timedelta

from django.contrib.auth.models import Permission
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from NEMO.models import (
    Account,
    Area,
    AreaAccessRecord,
    Consumable,
    ConsumableWithdraw,
    Project,
    Reservation,
    StaffCharge,
    Tool,
    TrainingSession,
    UsageEvent,
    User,
)
from NEMO.tests.test_utilities import NEMOTestCaseMixin


class BillingAPIQueryCountTestCase(NEMOTestCaseMixin, TestCase):
    def setUp(self):
        self.tool = Tool.objects.create(name="query_tool")
        self.area = Area.objects.create(name="Query Cleanroom")
        self.consumable = Consumable.objects.create(
            name="Query Consumable", quantity=1000, reminder_threshold=1, reminder_email="test@example.com"
        )
        self.project = Project.objects.create(
            name="Query Project", account=Account.objects.create(name="Query Account"), application_identifier="Q1"
        )
        self.users = [
            User.objects.create(username=f"query_user{i}", first_name="Query", last_name=f"User{i}") for i in range(12)
        ]

    def add_billable_items(self, count):
        now = timezone.now()
        for i in range(count):
            customer, operator, validator, waiver = (self.users[(4 * i + j) % len(self.users)] for j in range(4))
            start, end = now - timedelta(minutes=1), now
            checks = dict(validated=True, validated_by=validator, waived=True, waived_by=waiver, waived_on=now)
            UsageEvent.objects.create(
                user=customer, operator=operator, tool=self.tool, project=self.project, start=start, end=end, **checks
            )
            staff_charge = StaffCharge.objects.create(
                staff_member=operator, customer=customer, project=self.project, start=start, end=end, **checks
            )
            AreaAccessRecord.objects.create(
                area=self.area,
                customer=customer,
                project=self.project,
                staff_charge=staff_charge,
                start=start,
                end=end,
                **checks,
            )
            Reservation.objects.create(
                user=customer,
                creator=customer,
                tool=self.tool,
                project=self.project,
                start=start,
                end=end,
                short_notice=False,
                missed=True,
                **checks,
            )
            ConsumableWithdraw.objects.create(
                customer=customer,
                merchant=operator,
                consumable=self.consumable,
                quantity=1,
                project=self.project,
                date=now,
                **checks,
            )
            TrainingSession.objects.create(
                trainer=operator,
                trainee=customer,
                tool=self.tool,
                project=self.project,
                duration=60,
                type=TrainingSession.Type.INDIVIDUAL,
                date=now,
                qualified=True,
                **checks,
            )

    def get_billing(self):
        today = timezone.localdate()
        # window starts yesterday so items created just before midnight are still included
        start, end = (today - timedelta(days=1)).strftime("%m/%d/%Y"), today.strftime("%m/%d/%Y")
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get("/api/billing/", {"start": start, "end": end})
        self.assertEqual(response.status_code, 200)
        return response.data, len(queries)

    def test_billing_query_count_does_not_grow_with_items(self):
        self.login_as_staff()
        staff_user = User.objects.get(username="test_staff")
        staff_user.user_permissions.add(Permission.objects.get(codename="use_billing_api"))

        self.add_billable_items(1)
        self.get_billing()  # warm the content type cache
        data, queries_for_one = self.get_billing()
        self.assertEqual(len(data), 6)

        self.add_billable_items(4)
        data, queries_for_five = self.get_billing()
        self.assertEqual(len(data), 30)
        self.assertEqual(queries_for_one, queries_for_five)
        models = {
            "tool_usage": UsageEvent,
            "area_access": AreaAccessRecord,
            "missed_reservation": Reservation,
            "staff_charge": StaffCharge,
            "consumable": ConsumableWithdraw,
            "training_session": TrainingSession,
        }
        for item in data:
            record = models[item["type"]].objects.get(pk=item["item_id"])
            self.assertEqual(item["validated_by"], record.validated_by.username)
            self.assertEqual(item["waived_by"], record.waived_by.username)
            if item["type"] == "area_access":
                self.assertEqual(
                    item["details"], f"Area accessed by {record.staff_charge.staff_member} on user's behalf"
                )
