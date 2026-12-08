"""Garden Setup DRF tests."""
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from .geocoding import GeocodingServiceError
from .models import GrowingSpace

class GardenSetupApiTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.sean = User.objects.create_user(
            username="sean_api_test",
            password="StrongPassword123!",
        )

        self.other_user = User.objects.create_user(
            username="other_api_test",
            password="StrongPassword123!",
        )

        self.client = APIClient()

        self.location = {
            "id": 1642911,
            "name": "Jakarta",
            "region": "DKI Jakarta",
            "country": "Indonesia",
            "latitude": "-6.200000",
            "longitude": "106.816666",
            "timezone": "Asia/Jakarta",
        }

        self.payload = {
            "name": "Balcony Jakarta",
            "environment": "outdoor",
            "space_type": "balcony",
            "geocoding_id": 1642911,
            "city": "Jakarta",
            "region": "DKI Jakarta",
            "country": "Indonesia",
            "latitude": "-6.200000",
            "longitude": "106.816666",
            "timezone": "Asia/Jakarta",
            "sunlight_range": "4-6",
            "light_exposure": "direct",
            "growing_medium": "soil",
            "rain_access": "exposed",
            "support_available": "yes",
            "pot_capacity": 3,
            "care_availability": "daily",
            "notes": "Testing REST API",
        }

    def authenticate(self):
        self.client.force_authenticate(user=self.sean)

    def test_guest_cannot_access_list(self):
        response = self.client.get("/api/v1/spaces/")

        self.assertIn(response.status_code, (401, 403))

    @patch("garden_setup.api.get_location_by_id")
    def test_create_list_update_delete(self, mock_location):
        self.authenticate()
        mock_location.return_value = self.location

        untrusted_payload = {
            **self.payload,
            "city": "Fake City",
            "country": "Fake Country",
            "latitude": "0",
            "longitude": "0",
            "timezone": "Fake/Timezone",
        }

        created = self.client.post(
            "/api/v1/spaces/",
            untrusted_payload,
            format="json",
        )

        self.assertEqual(created.status_code, 201, created.content)

        pk = created.data["id"]

        self.assertEqual(
            GrowingSpace.objects.get(pk=pk).user,
            self.sean,
        )

        self.assertEqual(created.data["city"], "Jakarta")
        self.assertEqual(created.data["country"], "Indonesia")
        self.assertEqual(created.data["latitude"], "-6.200000")
        self.assertEqual(created.data["longitude"], "106.816666")

        mock_location.assert_called_once_with(1642911)

        listed = self.client.get("/api/v1/spaces/")

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.data), 1)

        updated = self.client.patch(
            f"/api/v1/spaces/{pk}/",
            {"name": "New Balcony"},
            format="json",
        )

        self.assertEqual(updated.status_code, 200, updated.content)
        self.assertEqual(updated.data["name"], "New Balcony")

        deleted = self.client.delete(f"/api/v1/spaces/{pk}/")

        self.assertEqual(deleted.status_code, 204)
        self.assertFalse(
            GrowingSpace.objects.filter(pk=pk).exists()
        )

    def test_cannot_read_or_edit_another_users_space(self):
        other_space = GrowingSpace.objects.create(
            user=self.other_user,
            **self.payload,
        )

        self.authenticate()

        self.assertEqual(
            self.client.get("/api/v1/spaces/").data,
            [],
        )

        detail = self.client.get(
            f"/api/v1/spaces/{other_space.pk}/"
        )

        self.assertEqual(detail.status_code, 404)

        update = self.client.patch(
            f"/api/v1/spaces/{other_space.pk}/",
            {"name": "Not allowed"},
            format="json",
        )

        self.assertEqual(update.status_code, 404)

    def test_indoor_cannot_have_exposed_rain(self):
        self.authenticate()

        invalid = {
            **self.payload,
            "environment": "indoor",
            "rain_access": "exposed",
        }

        response = self.client.post(
            "/api/v1/spaces/",
            invalid,
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("rain_access", response.data)

    def test_other_type_requires_description(self):
        self.authenticate()

        invalid = {
            **self.payload,
            "space_type": "other",
            "other_space_type": "",
        }

        response = self.client.post(
            "/api/v1/spaces/",
            invalid,
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("other_space_type", response.data)

    def test_guest_cannot_search_locations(self):
        response = self.client.get(
            "/api/v1/locations/search/?q=Jakarta"
        )

        self.assertIn(response.status_code, (401, 403))

    @patch("garden_setup.api.search_locations")
    def test_authenticated_user_can_search_locations(self, mock_search):
        self.authenticate()
        mock_search.return_value = [self.location]

        response = self.client.get(
            "/api/v1/locations/search/?q=Jakarta"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["results"], [self.location])

        mock_search.assert_called_once_with("Jakarta")

    @patch("garden_setup.api.search_locations")
    def test_short_search_returns_empty_results(self, mock_search):
        self.authenticate()

        response = self.client.get(
            "/api/v1/locations/search/?q=J"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["results"], [])

        mock_search.assert_not_called()

    @patch("garden_setup.api.search_locations")
    def test_location_search_service_failure(self, mock_search):
        self.authenticate()

        mock_search.side_effect = GeocodingServiceError(
            "Service unavailable"
        )

        response = self.client.get(
            "/api/v1/locations/search/?q=Jakarta"
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["results"], [])

    @patch("garden_setup.api.get_location_by_id")
    def test_create_rejects_unverified_location(self, mock_location):
        self.authenticate()
        mock_location.return_value = None

        response = self.client.post(
            "/api/v1/spaces/",
            self.payload,
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("geocoding_id", response.data)

    @patch("garden_setup.api.get_location_by_id")
    def test_create_returns_503_when_location_service_fails(
        self,
        mock_location,
    ):
        self.authenticate()

        mock_location.side_effect = GeocodingServiceError(
            "Service unavailable"
        )

        response = self.client.post(
            "/api/v1/spaces/",
            self.payload,
            format="json",
        )

        self.assertEqual(response.status_code, 503)
