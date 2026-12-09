"""Plant Care REST API tests. Run: python manage.py test plant_care.test_api"""
from datetime import date, datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from garden_setup.models import GrowingSpace
from my_plants.models import Plant
from plant_care.models import CareTask, PlantCareSpace
from plant_care.weather import ForecastUnavailable

LIST_URL = "/api/v1/care-tasks/"


def detail_url(pk):
    return f"{LIST_URL}{pk}/"


class PlantCareApiTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.user = User.objects.create_user(
            username="care_api_user", password="StrongPassword123!"
        )
        self.other = User.objects.create_user(
            username="other_care_user", password="StrongPassword123!"
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

        today = timezone.localdate()
        self.today = today
        self.plant = Plant.objects.create(
            owner=self.user,
            name="Cherry Tomato",
            species_name="Solanum lycopersicum",
            planted_on=today - timedelta(days=14),
        )
        self.finished_plant = Plant.objects.create(
            owner=self.user,
            name="Old Mint",
            species_name="Mentha",
            planted_on=today - timedelta(days=60),
            growth_stage=Plant.Stage.FINISHED,
        )
        self.other_plant = Plant.objects.create(
            owner=self.other,
            name="Other Basil",
            species_name="Ocimum basilicum",
        )

        self.space = GrowingSpace.objects.create(
            user=self.user,
            name="Balcony",
            environment=GrowingSpace.Environment.OUTDOOR,
            space_type=GrowingSpace.SpaceType.BALCONY,
            geocoding_id=1645528,
            city="Depok",
            region="West Java",
            country="Indonesia",
            latitude=-6.402484,
            longitude=106.794243,
            timezone="Asia/Jakarta",
            sunlight_range=GrowingSpace.SunlightRange.HOURS_4_6,
            light_exposure=GrowingSpace.LightExposure.DIRECT,
            growing_medium=GrowingSpace.GrowingMedium.SOIL,
            rain_access=GrowingSpace.RainAccess.SHELTERED,
            support_available=GrowingSpace.SupportAvailability.YES,
            pot_capacity=5,
            care_availability=GrowingSpace.CareAvailability.DAILY,
        )
        self.other_space = GrowingSpace.objects.create(
            user=self.other,
            name="Other Rooftop",
            environment=GrowingSpace.Environment.OUTDOOR,
            space_type=GrowingSpace.SpaceType.ROOFTOP,
            geocoding_id=1642911,
            city="Jakarta",
            region="DKI Jakarta",
            country="Indonesia",
            latitude=-6.208763,
            longitude=106.845599,
            timezone="Asia/Jakarta",
            sunlight_range=GrowingSpace.SunlightRange.HOURS_6_8,
            light_exposure=GrowingSpace.LightExposure.DIRECT,
            growing_medium=GrowingSpace.GrowingMedium.SOIL,
            rain_access=GrowingSpace.RainAccess.EXPOSED,
            support_available=GrowingSpace.SupportAvailability.NO,
            pot_capacity=5,
            care_availability=GrowingSpace.CareAvailability.WEEKLY,
        )

        self.task = CareTask.objects.create(
            plant=self.plant,
            title="Water tomato",
            action_type="Watering",
            due_date=today,
            repeat_every=3,
            instructions="Check top soil first.",
        )
        self.overdue_task = CareTask.objects.create(
            plant=self.plant,
            title="Prune lower leaves",
            action_type="Pruning",
            due_date=today - timedelta(days=2),
        )
        self.other_task = CareTask.objects.create(
            plant=self.other_plant,
            title="Foreign task",
            action_type="Inspection",
            due_date=today,
        )

    def test_anonymous_is_rejected_and_token_login_works(self):
        guest = APIClient()
        resp = guest.get(LIST_URL)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json()["status_code"], 401)

        login = guest.post(
            "/api/v1/auth/token/",
            {"username": "care_api_user", "password": "StrongPassword123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        guest.credentials(HTTP_AUTHORIZATION=f"Token {login.json()['token']}")
        authed = guest.get(LIST_URL)
        self.assertEqual(authed.status_code, 200)
        ids = [item["id"] for item in authed.json()]
        self.assertCountEqual(ids, [self.task.pk, self.overdue_task.pk])

    def test_ownership_and_computed_fields(self):
        self.assertEqual(self.client.get(detail_url(self.other_task.pk)).status_code, 404)

        resp = self.client.get(detail_url(self.overdue_task.pk))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["plant_name"], "Cherry Tomato")
        self.assertEqual(data["plant_species"], "Solanum lycopersicum")
        self.assertEqual(data["plant_status"], "active")
        self.assertTrue(data["overdue"])
        self.assertEqual(data["repeat_label"], "Does not repeat")

        resp_repeat = self.client.get(detail_url(self.task.pk))
        self.assertEqual(resp_repeat.json()["repeat_label"], "Every 3 days")
        self.assertFalse(resp_repeat.json()["overdue"])

    def test_create_update_delete_and_completed_edit_guard(self):
        create_resp = self.client.post(
            LIST_URL,
            {
                "plant": self.plant.pk,
                "title": "<b>Feed fertilizer</b>",
                "action_type": "Fertilizing",
                "due_date": (self.today + timedelta(days=2)).isoformat(),
                "repeat_every": 7,
                "instructions": "<i>Dilute 50%</i>",
            },
            format="json",
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.json())
        created = create_resp.json()
        self.assertEqual(created["title"], "Feed fertilizer")
        self.assertEqual(created["instructions"], "Dilute 50%")
        self.assertEqual(created["plant_name"], "Cherry Tomato")

        patch_resp = self.client.patch(
            detail_url(created["id"]),
            {"title": "Feed organic fertilizer"},
            format="json",
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.json()["title"], "Feed organic fertilizer")

        # Complete -> edit must be rejected -> delete works.
        self.assertEqual(
            self.client.post(f"{detail_url(created['id'])}complete/").status_code, 200
        )
        edit_completed = self.client.patch(
            detail_url(created["id"]), {"title": "Should fail"}, format="json"
        )
        self.assertEqual(edit_completed.status_code, 400)

        del_resp = self.client.delete(detail_url(created["id"]))
        self.assertEqual(del_resp.status_code, 204)
        self.assertEqual(self.client.get(detail_url(created["id"])).status_code, 404)

    def test_validation_rejects_blank_html_title_foreign_plant_and_overflow(self):
        foreign_resp = self.client.post(
            LIST_URL,
            {
                "plant": self.other_plant.pk,
                "title": "Water",
                "action_type": "Watering",
                "due_date": self.today.isoformat(),
            },
            format="json",
        )
        self.assertEqual(foreign_resp.status_code, 400)
        self.assertIn("plant", foreign_resp.json())

        finished_resp = self.client.post(
            LIST_URL,
            {
                "plant": self.finished_plant.pk,
                "title": "Water finished",
                "action_type": "Watering",
                "due_date": self.today.isoformat(),
            },
            format="json",
        )
        self.assertEqual(finished_resp.status_code, 400)
        self.assertIn("plant", finished_resp.json())

        blank_resp = self.client.post(
            LIST_URL,
            {
                "plant": self.plant.pk,
                "title": "<script>   </script>",
                "action_type": "Watering",
                "due_date": self.today.isoformat(),
                "repeat_every": 0,
            },
            format="json",
        )
        self.assertEqual(blank_resp.status_code, 400)
        self.assertIn("title", blank_resp.json())
        self.assertIn("repeat_every", blank_resp.json())

        overflow_resp = self.client.post(
            LIST_URL,
            {
                "plant": self.plant.pk,
                "title": "Far future",
                "action_type": "Watering",
                "due_date": date.max.isoformat(),
                "repeat_every": 5,
            },
            format="json",
        )
        self.assertEqual(overflow_resp.status_code, 400)
        self.assertIn("repeat_every", overflow_resp.json())

    def test_complete_and_undo_recurring_and_conflict(self):
        complete_resp = self.client.post(f"{detail_url(self.task.pk)}complete/")
        self.assertEqual(complete_resp.status_code, 200)
        payload = complete_resp.json()
        self.assertTrue(payload["completed"])
        self.assertIsNotNone(payload["next_id"])
        self.assertEqual(payload["task"]["status"], "Completed")

        follow_up = CareTask.objects.get(pk=payload["next_id"])
        self.assertEqual(follow_up.due_date, self.today + timedelta(days=3))

        # Second complete is idempotent.
        second = self.client.post(f"{detail_url(self.task.pk)}complete/")
        self.assertEqual(second.status_code, 200)
        self.assertFalse(second.json()["completed"])

        # Untouched follow-up can be undone cleanly.
        undo_resp = self.client.post(f"{detail_url(self.task.pk)}undo/")
        self.assertEqual(undo_resp.status_code, 200)
        self.assertTrue(undo_resp.json()["undone"])
        self.assertEqual(undo_resp.json()["task"]["status"], "Pending")
        self.assertFalse(CareTask.objects.filter(pk=follow_up.pk).exists())

        # Complete again, modify follow-up, then undo must return 409.
        again = self.client.post(f"{detail_url(self.task.pk)}complete/")
        next_pk = again.json()["next_id"]
        CareTask.objects.filter(pk=next_pk).update(title="Edited follow-up")
        conflict = self.client.post(f"{detail_url(self.task.pk)}undo/")
        self.assertEqual(conflict.status_code, 409)

    def test_list_filters(self):
        upcoming = CareTask.objects.create(
            plant=self.plant,
            title="Inspect soil",
            action_type="Inspection",
            due_date=self.today + timedelta(days=5),
            instructions="Look for pests",
        )
        self.client.post(f"{detail_url(self.overdue_task.pk)}complete/")

        self.assertEqual(
            [t["id"] for t in self.client.get(LIST_URL, {"status": "Completed"}).json()],
            [self.overdue_task.pk],
        )
        self.assertEqual(
            [t["id"] for t in self.client.get(LIST_URL, {"action_type": "Inspection"}).json()],
            [upcoming.pk],
        )
        self.assertEqual(
            [t["id"] for t in self.client.get(LIST_URL, {"search": "pests"}).json()],
            [upcoming.pk],
        )
        self.assertEqual(
            [t["id"] for t in self.client.get(LIST_URL, {"time": "today"}).json()],
            [self.task.pk],
        )
        self.assertEqual(
            [t["id"] for t in self.client.get(LIST_URL, {"time": "upcoming"}).json()],
            [upcoming.pk],
        )
        self.assertEqual(
            self.client.get(LIST_URL, {"plant": "not-an-int"}).json(),
            [],
        )

    def test_weather_and_space_endpoints(self):
        # Missing/invalid plant param -> 400
        self.assertEqual(self.client.get(f"{LIST_URL}weather/").status_code, 400)
        self.assertEqual(
            self.client.get(f"{LIST_URL}weather/", {"plant": "abc"}).status_code, 400
        )
        # Foreign plant -> 404
        self.assertEqual(
            self.client.get(f"{LIST_URL}weather/", {"plant": self.other_plant.pk}).status_code,
            404,
        )

        # No space linked -> state no-location
        no_loc = self.client.get(f"{LIST_URL}weather/", {"plant": self.plant.pk})
        self.assertEqual(no_loc.status_code, 200)
        self.assertEqual(no_loc.json()["state"], "no-location")
        self.assertIsNone(no_loc.json()["space"])

        # Foreign space rejected -> 400; foreign plant -> 404
        self.assertEqual(
            self.client.post(
                f"{LIST_URL}space/",
                {"plant": self.plant.pk, "growing_space": self.other_space.pk},
                format="json",
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                f"{LIST_URL}space/",
                {"plant": self.other_plant.pk, "growing_space": self.space.pk},
                format="json",
            ).status_code,
            404,
        )

        # Assign owned space
        assign = self.client.post(
            f"{LIST_URL}space/",
            {"plant": self.plant.pk, "growing_space": self.space.pk},
            format="json",
        )
        self.assertEqual(assign.status_code, 200)
        self.assertEqual(assign.json()["space"]["id"], self.space.pk)
        self.assertEqual(
            PlantCareSpace.objects.get(plant=self.plant).growing_space_id, self.space.pk
        )

        # Mocked forecast -> ready with ISO dates
        sample_forecast = {
            "state": "ready",
            "demo": False,
            "days": [
                {
                    "date": self.today,
                    "low": 24,
                    "high": 31,
                    "rain": 40,
                    "mm": 1.2,
                    "label": "Partly cloudy",
                    "style": "mixed",
                    "icon": "cloudsun",
                }
            ],
        }
        with mock.patch("plant_care.api.forecast", return_value=sample_forecast):
            ready = self.client.get(f"{LIST_URL}weather/", {"plant": self.plant.pk})
        self.assertEqual(ready.status_code, 200)
        body = ready.json()
        self.assertEqual(body["state"], "ready")
        self.assertEqual(body["space"]["city"], "Depok")
        self.assertEqual(body["days"][0]["date"], self.today.isoformat())

        # Unavailable forecast -> 503
        with mock.patch("plant_care.api.forecast", side_effect=ForecastUnavailable("down")):
            unavail = self.client.get(f"{LIST_URL}weather/", {"plant": self.plant.pk})
        self.assertEqual(unavail.status_code, 503)
        self.assertEqual(unavail.json()["state"], "error")

        # Clear space with null
        cleared = self.client.post(
            f"{LIST_URL}space/",
            {"plant": self.plant.pk, "growing_space": None},
            format="json",
        )
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.json()["space"])

    def test_cross_plant_date_filters_use_each_plant_timezone(self):
        CareTask.objects.all().delete()
        PlantCareSpace.objects.create(plant=self.plant, growing_space=self.space)
        utc_plant = Plant.objects.create(
            owner=self.user,
            name="UTC Mint",
            species_name="Mentha",
        )

        # At 18:00 UTC on Dec 9, Jakarta (UTC+7) is already Dec 10.
        jkt_overdue = CareTask.objects.create(
            plant=self.plant,
            title="Jakarta Dec 9",
            action_type="Watering",
            due_date=date(2026, 12, 9),
        )
        jkt_today = CareTask.objects.create(
            plant=self.plant,
            title="Jakarta Dec 10",
            action_type="Watering",
            due_date=date(2026, 12, 10),
        )
        jkt_upcoming = CareTask.objects.create(
            plant=self.plant,
            title="Jakarta Dec 11",
            action_type="Watering",
            due_date=date(2026, 12, 11),
        )
        utc_today = CareTask.objects.create(
            plant=utc_plant,
            title="UTC Dec 9",
            action_type="Pruning",
            due_date=date(2026, 12, 9),
        )
        utc_upcoming = CareTask.objects.create(
            plant=utc_plant,
            title="UTC Dec 10",
            action_type="Pruning",
            due_date=date(2026, 12, 10),
        )

        frozen_utc = datetime(2026, 12, 9, 18, 0, tzinfo=dt_timezone.utc)
        with mock.patch("django.utils.timezone.now", return_value=frozen_utc):
            overdue_resp = self.client.get(LIST_URL, {"overdue": "1"})
            self.assertEqual(overdue_resp.status_code, 200)
            overdue_rows = overdue_resp.json()
            self.assertEqual([row["id"] for row in overdue_rows], [jkt_overdue.pk])
            self.assertTrue(overdue_rows[0]["overdue"])

            today_resp = self.client.get(LIST_URL, {"time": "today"})
            self.assertEqual(today_resp.status_code, 200)
            self.assertCountEqual(
                [row["id"] for row in today_resp.json()],
                [jkt_today.pk, utc_today.pk],
            )

            upcoming_resp = self.client.get(LIST_URL, {"time": "upcoming"})
            self.assertEqual(upcoming_resp.status_code, 200)
            self.assertCountEqual(
                [row["id"] for row in upcoming_resp.json()],
                [jkt_upcoming.pk, utc_upcoming.pk],
            )
