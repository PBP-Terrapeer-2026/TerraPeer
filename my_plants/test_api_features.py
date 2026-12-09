"""My Plants API beyond CRUD: stage changes, photos, check-ins, recap, stats, bulk delete, species.

Run: python manage.py test my_plants.test_api_features
"""
import io
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from main.models import GardenJournalEntry
from plant_care.models import CareTask
from .models import Plant, PlantCheckIn, PlantPhoto
from .services import CatalogUnavailable

BASE = "/api/v1/my-plants/"


def jpeg(color=(80, 140, 90), size=(640, 480)):
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return SimpleUploadedFile("plant.jpg", buffer.getvalue(), content_type="image/jpeg")


class ApiTestCase(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.user = User.objects.create_user("farel_feat", password="StrongPassword123!")
        self.other = User.objects.create_user("other_feat", password="StrongPassword123!")
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        today = timezone.localdate()
        self.basil = Plant.objects.create(owner=self.user, name="Basil", species_name="Ocimum basilicum",
                                          planted_on=today - timedelta(days=20))
        self.foreign = Plant.objects.create(owner=self.other, name="Mint", species_name="Mentha")

    def url(self, plant, suffix=""):
        return f"{BASE}{plant.pk}/{suffix}"


class StageApiTests(ApiTestCase):
    def test_changing_stage_requires_a_photo(self):
        response = self.client.post(self.url(self.basil, "stage/"), {"growth_stage": "flowering"}, format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("photo", response.json())
        self.basil.refresh_from_db()
        self.assertEqual(self.basil.growth_stage, "growing")

    def test_stage_change_with_photo_saves_stage_photo(self):
        response = self.client.post(self.url(self.basil, "stage/"),
                                    {"growth_stage": "flowering", "photo": jpeg(), "caption": "First buds"},
                                    format="multipart")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["growth_stage"], "flowering")
        self.assertEqual(body["growth_stage_label"], "Flowering")
        self.assertEqual(body["photo_added"]["kind"], "stage")
        self.assertEqual(body["photo_added"]["caption"], "First buds")
        self.assertEqual(body["photo_count"], 1)
        self.assertTrue(body["cover_photo_url"].endswith(f"/photos/{body['photo_added']['id']}/image/"))

    def test_same_stage_with_photo_adds_progress_photo(self):
        response = self.client.post(self.url(self.basil, "stage/"), {"growth_stage": "growing", "photo": jpeg()},
                                    format="multipart")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["photo_added"]["kind"], "progress")

    def test_same_stage_without_photo_changes_nothing(self):
        response = self.client.post(self.url(self.basil, "stage/"), {"growth_stage": "growing"}, format="multipart")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["photo_added"])

    def test_invalid_stage_and_invalid_image_are_rejected(self):
        response = self.client.post(self.url(self.basil, "stage/"), {"growth_stage": "rotten"}, format="multipart")
        self.assertEqual(response.status_code, 400)
        fake = SimpleUploadedFile("x.jpg", b"not an image", content_type="image/jpeg")
        response = self.client.post(self.url(self.basil, "stage/"), {"growth_stage": "fruiting", "photo": fake},
                                    format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertIn("photo", response.json())

    def test_cannot_change_another_users_plant(self):
        response = self.client.post(self.url(self.foreign, "stage/"), {"growth_stage": "flowering", "photo": jpeg()},
                                    format="multipart")
        self.assertEqual(response.status_code, 404)
        self.foreign.refresh_from_db()
        self.assertEqual(self.foreign.growth_stage, "growing")

    def test_growth_stage_stays_read_only_on_update(self):
        response = self.client.patch(self.url(self.basil), {"growth_stage": "finished"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.basil.refresh_from_db()
        self.assertEqual(self.basil.growth_stage, "growing")


class CreateWithPhotoTests(ApiTestCase):
    def test_create_with_first_photo(self):
        response = self.client.post(BASE, {"name": "Chili", "species_name": "Capsicum", "planted_on": "2026-11-01",
                                           "photo": jpeg()}, format="multipart")
        self.assertEqual(response.status_code, 201, response.json())
        plant = Plant.objects.get(pk=response.json()["id"])
        self.assertEqual(plant.owner, self.user)
        self.assertEqual(plant.photos.get().kind, PlantPhoto.Kind.START)
        self.assertNotIn("photo", response.json())

    def test_bad_photo_creates_nothing(self):
        fake = SimpleUploadedFile("x.jpg", b"nope", content_type="image/jpeg")
        response = self.client.post(BASE, {"name": "Chili", "species_name": "Capsicum", "photo": fake},
                                    format="multipart")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Plant.objects.filter(name="Chili").exists())

    def test_edit_with_photo_adds_progress_photo(self):
        response = self.client.patch(self.url(self.basil), {"notes": "  Pruned  ", "photo": jpeg()}, format="multipart")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["notes"], "Pruned")
        self.assertEqual(self.basil.photos.get().kind, PlantPhoto.Kind.PROGRESS)


class PhotoApiTests(ApiTestCase):
    def test_add_list_view_and_delete_photo(self):
        added = self.client.post(self.url(self.basil, "photos/"), {"photo": jpeg(), "caption": "Day 20"},
                                 format="multipart")
        self.assertEqual(added.status_code, 201)
        photo_id = added.json()["id"]
        self.assertEqual(added.json()["day"], 20)

        listed = self.client.get(self.url(self.basil, "photos/"))
        self.assertEqual([p["id"] for p in listed.json()], [photo_id])

        image = self.client.get(self.url(self.basil, f"photos/{photo_id}/image/"))
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image["Content-Type"], "image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(image.content)).format, "JPEG")
        self.assertIn("private", image["Cache-Control"])

        deleted = self.client.delete(self.url(self.basil, f"photos/{photo_id}/"))
        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(PlantPhoto.objects.filter(pk=photo_id).exists())

    def test_photo_is_required_and_validated(self):
        self.assertEqual(self.client.post(self.url(self.basil, "photos/"), {}, format="multipart").status_code, 400)
        big = SimpleUploadedFile("big.jpg", b"0" * (5 * 1024 * 1024 + 1), content_type="image/jpeg")
        self.assertEqual(self.client.post(self.url(self.basil, "photos/"), {"photo": big},
                                          format="multipart").status_code, 400)

    def test_other_users_photos_are_404(self):
        photo = PlantPhoto.objects.create(plant=self.foreign, image=b"x", width=1, height=1, stage="growing")
        for method, url in [("get", self.url(self.foreign, "photos/")),
                            ("get", self.url(self.foreign, f"photos/{photo.pk}/image/")),
                            ("delete", self.url(self.foreign, f"photos/{photo.pk}/")),
                            ("get", self.url(self.basil, f"photos/{photo.pk}/image/")),
                            ("delete", self.url(self.basil, f"photos/{photo.pk}/"))]:
            with self.subTest(method=method, url=url):
                self.assertEqual(getattr(self.client, method)(url).status_code, 404)
        self.assertTrue(PlantPhoto.objects.filter(pk=photo.pk).exists())

    def test_photos_need_authentication(self):
        anonymous = APIClient()
        self.assertEqual(anonymous.get(self.url(self.basil, "photos/")).status_code, 401)


class CheckInApiTests(ApiTestCase):
    def test_one_check_in_per_day(self):
        first = self.client.post(self.url(self.basil, "check-ins/"), {"condition": "wilting", "note": " dry "},
                                 format="json")
        self.assertEqual(first.status_code, 201)
        self.assertTrue(first.json()["needs_attention"])
        self.assertEqual(first.json()["note"], "dry")
        second = self.client.post(self.url(self.basil, "check-ins/"), {"condition": "normal"}, format="json")
        self.assertEqual(second.status_code, 409)
        self.assertEqual(second.json()["status_code"], 409)

    def test_list_and_delete(self):
        check_in = PlantCheckIn.objects.create(plant=self.basil, condition="normal")
        listed = self.client.get(self.url(self.basil, "check-ins/"))
        self.assertEqual(listed.json()[0]["condition_label"], "Growing normally")
        self.assertEqual(self.client.delete(self.url(self.basil, f"check-ins/{check_in.pk}/")).status_code, 204)

    def test_invalid_condition_and_foreign_plant(self):
        self.assertEqual(self.client.post(self.url(self.basil, "check-ins/"), {"condition": "dead"},
                                          format="json").status_code, 400)
        self.assertEqual(self.client.post(self.url(self.foreign, "check-ins/"), {"condition": "normal"},
                                          format="json").status_code, 404)
        foreign_check = PlantCheckIn.objects.create(plant=self.foreign, condition="normal")
        self.assertEqual(self.client.delete(self.url(self.basil, f"check-ins/{foreign_check.pk}/")).status_code, 404)


class ListFiltersAndStatsTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        today = timezone.localdate()
        self.chili = Plant.objects.create(owner=self.user, name="Chili", species_name="Capsicum",
                                          planted_on=today - timedelta(days=5), growth_stage="flowering")
        self.lettuce = Plant.objects.create(owner=self.user, name="Lettuce", species_name="Lactuca",
                                            planted_on=today - timedelta(days=60), growth_stage="finished")
        PlantCheckIn.objects.create(plant=self.basil, condition="normal")
        PlantCheckIn.objects.create(plant=self.chili, condition="pests")

    def names(self, query):
        response = self.client.get(BASE + query)
        self.assertEqual(response.status_code, 200, response.content)
        return sorted(p["name"] for p in response.json())

    def test_health_filter(self):
        self.assertEqual(self.names("?health=attention"), ["Chili"])
        self.assertEqual(self.names("?health=normal"), ["Basil"])
        self.assertEqual(self.names("?health=none"), ["Lettuce"])

    def test_planted_date_filters(self):
        since = (timezone.localdate() - timedelta(days=30)).isoformat()
        self.assertEqual(self.names(f"?planted_from={since}"), ["Basil", "Chili"])
        self.assertEqual(self.names(f"?planted_to={since}"), ["Lettuce"])
        self.assertEqual(self.client.get(BASE + "?planted_from=yesterday").status_code, 400)
        response = self.client.get(BASE + "?planted_from=2026-12-01&planted_to=2026-01-01")
        self.assertEqual(response.status_code, 400)
        self.assertIn("planted_to", response.json())

    def test_list_items_carry_cover_and_latest_condition(self):
        PlantPhoto.objects.create(plant=self.chili, image=b"x", width=1, height=1, stage="flowering")
        chili = next(p for p in self.client.get(BASE).json() if p["name"] == "Chili")
        self.assertEqual(chili["latest_condition"], "pests")
        self.assertEqual(chili["photo_count"], 1)
        self.assertEqual(chili["check_in_count"], 1)
        self.assertIsNotNone(chili["cover_photo_url"])

    def test_list_query_count_does_not_grow_with_plants(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(BASE)
            return len(ctx.captured_queries)

        before = count()
        for i in range(10):
            plant = Plant.objects.create(owner=self.user, name=f"Extra {i}", species_name="Herb")
            PlantPhoto.objects.create(plant=plant, image=b"x", width=1, height=1, stage="growing")
            PlantCheckIn.objects.create(plant=plant, condition="normal")
        self.assertEqual(count(), before)

    def test_stats(self):
        stats = self.client.get(BASE + "stats/").json()
        self.assertEqual(stats["total"], 3)
        self.assertEqual(stats["active"], 2)
        self.assertEqual(stats["flowering"], 1)
        self.assertEqual(stats["finished"], 1)
        self.assertEqual(stats["needs_attention"], 1)


class BulkDeleteApiTests(ApiTestCase):
    def test_bulk_delete_own_plants(self):
        chili = Plant.objects.create(owner=self.user, name="Chili", species_name="Capsicum")
        response = self.client.post(BASE + "bulk-delete/", {"ids": [self.basil.pk, chili.pk]}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deleted_ids"], sorted([self.basil.pk, chili.pk]))
        self.assertFalse(Plant.objects.filter(pk__in=[self.basil.pk, chili.pk]).exists())

    def test_foreign_or_missing_ids_delete_nothing(self):
        response = self.client.post(BASE + "bulk-delete/", {"ids": [self.basil.pk, self.foreign.pk]}, format="json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["missing_ids"], [self.foreign.pk])
        self.assertTrue(Plant.objects.filter(pk=self.basil.pk).exists())
        self.assertTrue(Plant.objects.filter(pk=self.foreign.pk).exists())

    def test_protected_plant_blocks_the_whole_batch(self):
        chili = Plant.objects.create(owner=self.user, name="Chili", species_name="Capsicum")
        GardenJournalEntry.objects.create(user=self.user, plant=chili, plant_name="Chili",
                                          entry_type=GardenJournalEntry.ENTRY_TYPE_CHOICES[0][0],
                                          title="Note", notes="Fine", entry_date=timezone.localdate())
        response = self.client.post(BASE + "bulk-delete/", {"ids": [self.basil.pk, chili.pk]}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(Plant.objects.filter(pk__in=[self.basil.pk, chili.pk]).count(), 2)

    def test_validation(self):
        self.assertEqual(self.client.post(BASE + "bulk-delete/", {"ids": []}, format="json").status_code, 400)
        self.assertEqual(self.client.post(BASE + "bulk-delete/", {"ids": list(range(1, 52))},
                                          format="json").status_code, 400)

    def test_single_delete_with_care_task_is_409(self):
        CareTask.objects.create(plant=self.basil, title="Water", action_type=CareTask.ACTIONS[0][0],
                                due_date=timezone.localdate())
        response = self.client.delete(self.url(self.basil))
        self.assertEqual(response.status_code, 409)


class RecapApiTests(ApiTestCase):
    def test_recap_for_finished_plant(self):
        self.client.post(self.url(self.basil, "photos/"), {"photo": jpeg()}, format="multipart")
        self.client.post(self.url(self.basil, "stage/"), {"growth_stage": "finished", "photo": jpeg((200, 90, 60))},
                         format="multipart")
        PlantCheckIn.objects.create(plant=self.basil, condition="normal")
        recap = self.client.get(self.url(self.basil, "recap/")).json()
        self.assertTrue(recap["finished"])
        self.assertEqual(recap["total_days"], 20)
        self.assertEqual(recap["photo_count"], 2)
        self.assertEqual(recap["healthy_pct"], 100)
        self.assertEqual([c["stage"] for c in recap["chapters"]], ["growing", "finished"])
        self.assertEqual(recap["segments"][0]["stage"], "growing")
        self.assertIsNotNone(recap["first_photo"])
        self.assertIsNotNone(recap["last_photo"])

    def test_recap_without_photos_and_for_foreign_plant(self):
        recap = self.client.get(self.url(self.basil, "recap/")).json()
        self.assertFalse(recap["finished"])
        self.assertEqual(recap["photo_count"], 0)
        self.assertIsNone(recap["healthy_pct"])
        self.assertEqual(self.client.get(self.url(self.foreign, "recap/")).status_code, 404)


class SpeciesApiTests(ApiTestCase):
    @mock.patch("my_plants.api.search_species", return_value=[{"id": 1, "name": "Basil", "scientific_name": "Ocimum"}])
    def test_species_search(self, search):
        response = self.client.get(BASE + "species/?q=bas")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["name"], "Basil")
        search.assert_called_once_with("bas")

    def test_species_needs_a_query(self):
        self.assertEqual(self.client.get(BASE + "species/?q=b").status_code, 400)

    @mock.patch("my_plants.api.search_species", side_effect=CatalogUnavailable("Plant lookup is unavailable."))
    def test_species_catalogue_down(self, _search):
        response = self.client.get(BASE + "species/?q=basil")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "Plant lookup is unavailable.")


@override_settings(REST_FRAMEWORK={
    **__import__("django.conf").conf.settings.REST_FRAMEWORK,
    "DEFAULT_THROTTLE_RATES": {**__import__("django.conf").conf.settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"],
                               "uploads": "3/min"},
})
class UploadThrottleTests(ApiTestCase):
    def test_writes_are_rate_limited_per_account_but_reads_are_not(self):
        from rest_framework.settings import api_settings
        from rest_framework.throttling import ScopedRateThrottle

        with mock.patch.object(ScopedRateThrottle, "THROTTLE_RATES", api_settings.DEFAULT_THROTTLE_RATES):
            codes = [self.client.post(self.url(self.basil, "check-ins/"), {"condition": "dead"}, format="json").status_code
                     for _ in range(4)]
            self.assertEqual(codes[:3], [400, 400, 400])
            self.assertEqual(codes[3], 429)
            self.assertEqual(self.client.get(BASE).status_code, 200)
