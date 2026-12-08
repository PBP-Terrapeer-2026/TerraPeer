"""Garden Journal REST API tests. Run: python manage.py test main.test_api"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from my_plants.models import Plant
from .models import GardenJournalEntry

LIST_URL = "/api/v1/journal-entries/"


def detail_url(pk):
    return f"{LIST_URL}{pk}/"


class GardenJournalApiTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.user = User.objects.create_user(
            username="pika_api", password="StrongPassword123!"
        )
        self.other = User.objects.create_user(
            username="other_api", password="StrongPassword123!"
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

        today = timezone.localdate()
        self.tomato = Plant.objects.create(
            owner=self.user,
            name="Tomato 1",
            species_name="Solanum lycopersicum",
            growth_stage=Plant.Stage.FRUITING,
        )
        self.basil = Plant.objects.create(
            owner=self.user,
            name="Basil",
            species_name="Ocimum basilicum",
            growth_stage=Plant.Stage.GROWING,
        )
        self.foreign_plant = Plant.objects.create(
            owner=self.other,
            name="Secret Mint",
            species_name="Mentha",
        )

        self.entry_growth = GardenJournalEntry.objects.create(
            user=self.user,
            plant=self.tomato,
            plant_name=self.tomato.name,
            entry_date=today,
            entry_type="growth",
            title="Fruits turning orange",
            notes="Two tomatoes turning orange. Leaves look healthy.",
            condition="normal",
            weather_condition="sunny",
            weather_summary="31° · Sunny",
        )
        self.entry_harvest = GardenJournalEntry.objects.create(
            user=self.user,
            plant=self.basil,
            plant_name=self.basil.name,
            entry_date=today - timedelta(days=45),
            entry_type="harvest",
            title="First basil harvest",
            notes="Cut top leaves for cooking.",
            condition="normal",
            harvest_quantity="120.00",
            harvest_unit="grams",
            weather_condition="partly_cloudy",
            weather_summary="29° · Partly Cloudy",
        )
        self.foreign_entry = GardenJournalEntry.objects.create(
            user=self.other,
            plant=self.foreign_plant,
            plant_name=self.foreign_plant.name,
            entry_date=today,
            entry_type="issue",
            title="Private issue",
            notes="Other user note.",
        )

    def test_guest_gets_401(self):
        response = APIClient().get(LIST_URL)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["status_code"], 401)

    def test_list_returns_only_own_entries_with_metadata(self):
        response = self.client.get(LIST_URL)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data), 2)
        first = data[0]
        self.assertEqual(first["title"], "Fruits turning orange")
        self.assertEqual(first["plant_name"], "Tomato 1")
        self.assertEqual(first["plant_stage"], "fruiting")
        self.assertEqual(first["condition"], "normal")
        self.assertEqual(first["condition_display"], "Growing normally")
        self.assertEqual(first["weather_condition"], "sunny")

    def test_cannot_access_or_reference_other_users_data(self):
        self.assertEqual(
            self.client.get(detail_url(self.foreign_entry.pk)).status_code, 404
        )
        resp = self.client.post(
            LIST_URL,
            {
                "plant": self.foreign_plant.pk,
                "entry_date": timezone.localdate().isoformat(),
                "entry_type": "growth",
                "title": "Intrusion",
                "notes": "Should fail",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("plant", resp.json())

    def test_create_entry_with_condition_and_weather(self):
        resp = self.client.post(
            LIST_URL,
            {
                "plant": self.tomato.pk,
                "entry_date": timezone.localdate().isoformat(),
                "entry_type": "issue",
                "title": "Lower leaves yellowing",
                "notes": "Noticed two yellow leaves near the base.",
                "condition": "yellow_leaves",
                "weather_condition": "cloudy",
                "weather_summary": "27° · Cloudy",
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 201)
        body = resp.json()
        self.assertEqual(body["plant_name"], "Tomato 1")
        self.assertEqual(body["condition"], "yellow_leaves")
        self.assertEqual(body["condition_display"], "Yellow leaves")
        self.assertIsNone(body["harvest_quantity"])
        self.assertEqual(body["harvest_unit"], "")

    def test_harvest_requires_nonnegative_quantity(self):
        bad = self.client.post(
            LIST_URL,
            {
                "plant": self.tomato.pk,
                "entry_date": timezone.localdate().isoformat(),
                "entry_type": "harvest",
                "title": "Harvest without quantity",
                "notes": "Missing quantity",
            },
            format="json",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("harvest_quantity", bad.json())

        good = self.client.post(
            LIST_URL,
            {
                "plant": self.tomato.pk,
                "entry_date": timezone.localdate().isoformat(),
                "entry_type": "harvest",
                "title": "Cherry tomato harvest",
                "notes": "Picked 5 ripe tomatoes.",
                "condition": "normal",
                "harvest_quantity": "250.5",
                "harvest_unit": "grams",
            },
            format="json",
        )
        self.assertEqual(good.status_code, 201)
        self.assertEqual(good.json()["harvest_unit"], "grams")

    def test_update_and_delete_entry(self):
        patch_resp = self.client.patch(
            detail_url(self.entry_growth.pk),
            {"condition": "wilting", "title": "Needs water"},
            format="json",
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.json()["condition"], "wilting")
        self.assertEqual(patch_resp.json()["title"], "Needs water")

        del_resp = self.client.delete(detail_url(self.entry_growth.pk))
        self.assertEqual(del_resp.status_code, 204)
        self.assertFalse(
            GardenJournalEntry.objects.filter(pk=self.entry_growth.pk).exists()
        )

    def test_filters_search_and_ordering(self):
        by_search = self.client.get(LIST_URL, {"search": "orange"})
        self.assertEqual([e["id"] for e in by_search.json()], [self.entry_growth.pk])

        by_type = self.client.get(LIST_URL, {"entry_type": "harvest"})
        self.assertEqual([e["id"] for e in by_type.json()], [self.entry_harvest.pk])

        by_period = self.client.get(LIST_URL, {"period": "1m"})
        self.assertEqual([e["id"] for e in by_period.json()], [self.entry_growth.pk])

        by_plant = self.client.get(LIST_URL, {"plant": str(self.basil.pk)})
        self.assertEqual([e["id"] for e in by_plant.json()], [self.entry_harvest.pk])

        oldest_first = self.client.get(LIST_URL, {"ordering": "entry_date"})
        self.assertEqual(
            [e["id"] for e in oldest_first.json()],
            [self.entry_harvest.pk, self.entry_growth.pk],
        )

    def test_evaluation_endpoint(self):
        today = timezone.localdate()
        resp = self.client.get(
            f"{LIST_URL}evaluation/", {"month": today.strftime("%Y-%m")}
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["total_entries"], 1)
        self.assertEqual(body["growth_count"], 1)
        self.assertEqual(body["plant_count"], 1)
        self.assertTrue(len(body["weekly_activity"]) >= 4)
