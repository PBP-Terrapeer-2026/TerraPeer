"""Account API for the Flutter app. Run: python manage.py test main.test_api_auth"""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient


class AuthApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def register(self, **data):
        payload = {"username": "nadia", "password1": "Garden-Pass-2026", "password2": "Garden-Pass-2026"}
        payload.update(data)
        return self.client.post("/api/v1/auth/register/", payload, format="json")

    def test_register_returns_token_that_works(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body["user"]["username"], "nadia")
        self.assertNotIn("password1", body)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {body['token']}")
        me = self.client.get("/api/v1/auth/me/")
        self.assertEqual(me.json()["username"], "nadia")

    def test_register_validation(self):
        self.assertIn("password2", self.register(password2="Different-Pass-2026").json())
        self.assertIn("password1", self.register(password1="123", password2="123").json())
        self.assertIn("password1", self.register(password1="password123", password2="password123").json())
        self.assertIn("username", self.register(username="bad name!").json())
        get_user_model().objects.create_user("Taken", password="x")
        self.assertIn("username", self.register(username="taken").json())
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_logout_deletes_the_token(self):
        token = self.register().json()["token"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        self.assertEqual(self.client.post("/api/v1/auth/logout/").status_code, 204)
        self.assertFalse(Token.objects.filter(key=token).exists())
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 401)

    def test_logout_and_me_need_a_token(self):
        self.assertEqual(self.client.post("/api/v1/auth/logout/").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 401)

    def test_login_after_register(self):
        self.register()
        response = self.client.post("/api/v1/auth/token/", {"username": "nadia", "password": "Garden-Pass-2026"},
                                    format="json")
        self.assertEqual(response.status_code, 200)
        self.assertIn("token", response.json())

    def test_register_is_rate_limited(self):
        codes = [self.register(username=f"user{i}").status_code for i in range(6)]
        self.assertEqual(codes[:5], [201] * 5)
        self.assertEqual(codes[5], 429)
