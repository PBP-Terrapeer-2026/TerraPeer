"""DRF API terpisah dari URL Django web lama."""
from django.urls import include, path, re_path
from drf_spectacular.utils import extend_schema
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.permissions import AllowAny
from rest_framework.routers import DefaultRouter
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.response import Response
from rest_framework.views import APIView

from garden_setup.api import GrowingSpaceViewSet, LocationSearchAPIView
from garden_planning.api import (
    PlanItemsView,
    PlanViewSet,
    PlantRecommendationView,
    PotViewSet,
)
from my_plants.api import MyPlantViewSet
from plant_care.api import CareTaskViewSet
from main.api import JournalEntryViewSet
from main.auth_forms import RegisterForm

from .api_exceptions import api_not_found


@extend_schema(tags=["auth"], summary="Log in and get an API token")
class LoginView(ObtainAuthToken):
    """POST username + password, returns {"token": "..."}. Limited to 10 tries per minute."""

    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"


class RegisterView(APIView):
    """Create accounts using the website's password and username rules."""

    permission_classes = [AllowAny]

    def post(self, request):
        form = RegisterForm(data=request.data)
        if not form.is_valid():
            errors = {field: list(messages) for field, messages in form.errors.items()}
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        user = form.save()
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {"token": token.key, "username": user.username},
            status=status.HTTP_201_CREATED,
        )


router = DefaultRouter()
router.register(r"spaces", GrowingSpaceViewSet, basename="api-spaces")
router.register(r"plans", PlanViewSet, basename="api-plans")
router.register(r"pots", PotViewSet, basename="api-pots")
router.register(r"my-plants", MyPlantViewSet, basename="api-my-plants")
router.register(r"care-tasks", CareTaskViewSet, basename="api-care-tasks")
router.register(r"journal-entries", JournalEntryViewSet, basename="api-journal")

urlpatterns = [
    path("auth/token/", LoginView.as_view(), name="api-token"),
    path("auth/register/", RegisterView.as_view(), name="api-register"),
    path("plant-recommendations/", PlantRecommendationView.as_view(), name="api-plant-recommendations"),
    path("locations/search/", LocationSearchAPIView.as_view(), name="api-location-search"),
    path("plans/<int:plan_pk>/items/", PlanItemsView.as_view(), name="api-plan-items"),
    path(
        "plans/<int:plan_pk>/items/<int:item_pk>/",
        PlanItemsView.as_view(),
        name="api-plan-item-detail",
    ),
    # Automatic API documentation (OpenAPI 3).
    path("schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api-schema"), name="api-docs"),
    path("redoc/", SpectacularRedocView.as_view(url_name="api-schema"), name="api-redoc"),
    path("", include(router.urls)),
    # Unknown API paths answer with JSON, not the HTML 404 page. Only paths
    # ending in "/" so APPEND_SLASH still redirects "/api/v1/my-plants".
    re_path(r"^.*/$", api_not_found),
]
