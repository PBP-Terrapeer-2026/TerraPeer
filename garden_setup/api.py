"""Garden Setup: data ruang tanam milik masing-masing pengguna."""
from rest_framework import serializers, viewsets, status
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import APIException
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .geocoding import (
    GeocodingServiceError,
    get_location_by_id,
    search_locations,
)

from .models import GrowingSpace

class LocationServiceUnavailable(APIException):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    default_detail = (
        "Location service is temporarily unavailable. Please try again."
    )
    default_code = "location_service_unavailable"

class LocationSearchResponseSerializer(serializers.Serializer):
    results = serializers.ListField(
        child=serializers.JSONField()
    )
    error = serializers.CharField(required=False)

class GrowingSpaceSerializer(serializers.ModelSerializer):
    class Meta:
        model = GrowingSpace
        fields = (
            "id",
            "name",
            "environment",
            "space_type",
            "other_space_type",
            "geocoding_id",
            "city",
            "region",
            "country",
            "latitude",
            "longitude",
            "timezone",
            "sunlight_range",
            "light_exposure",
            "growing_medium",
            "rain_access",
            "support_available",
            "pot_capacity",
            "care_availability",
            "notes",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_at", "updated_at")

    def validate(self, attrs):
        instance = self.instance

        environment = attrs.get(
            "environment",
            getattr(instance, "environment", None),
        )
        rain_access = attrs.get(
            "rain_access",
            getattr(instance, "rain_access", None),
        )
        space_type = attrs.get(
            "space_type",
            getattr(instance, "space_type", None),
        )
        other_type = attrs.get(
            "other_space_type",
            getattr(instance, "other_space_type", ""),
        )

        if (
            environment == GrowingSpace.Environment.INDOOR
            and rain_access == GrowingSpace.RainAccess.EXPOSED
        ):
            raise serializers.ValidationError({
                "rain_access": "Indoor spaces must be sheltered."
            })

        if (
            space_type == GrowingSpace.SpaceType.OTHER
            and not (other_type or "").strip()
        ):
            raise serializers.ValidationError({
                "other_space_type": "Specify the space type."
            })

        if space_type != GrowingSpace.SpaceType.OTHER:
            attrs["other_space_type"] = ""

        # Location verification
        location_id = attrs.get(
            "geocoding_id",
            getattr(instance, "geocoding_id", None),
        )

        if location_id is None:
            return attrs

        try:
            location_id = int(location_id)
        except (TypeError, ValueError):
            raise serializers.ValidationError({
                "geocoding_id": "Please select a valid location."
            })

        if not (0 < location_id <= 9223372036854775807):
            raise serializers.ValidationError({
                "geocoding_id": "Invalid location ID."
            })

        location_changed = (
            instance is None
            or location_id != instance.geocoding_id
        )

        if location_changed:
            try:
                location = get_location_by_id(location_id)
            except GeocodingServiceError as exc:
                raise LocationServiceUnavailable() from exc

            if location is None:
                raise serializers.ValidationError({
                    "geocoding_id": (
                        "Location could not be verified. "
                        "Please select another city."
                    )
                })
        else:
            # Preserve previously verified metadata.
            location = {
                "id": instance.geocoding_id,
                "name": instance.city,
                "region": instance.region,
                "country": instance.country,
                "latitude": instance.latitude,
                "longitude": instance.longitude,
                "timezone": instance.timezone,
            }

        # Never trust location metadata sent directly by the client.
        attrs.update({
            "geocoding_id": location["id"],
            "city": location["name"],
            "region": location["region"],
            "country": location["country"],
            "latitude": location["latitude"],
            "longitude": location["longitude"],
            "timezone": location["timezone"],
        })

        return attrs


class GrowingSpaceViewSet(viewsets.ModelViewSet):
    serializer_class = GrowingSpaceSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return GrowingSpace.objects.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class LocationSearchAPIView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="q",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Location name to search.",
            )
        ],
        responses=LocationSearchResponseSerializer,
    )

    def get(self, request):
        query = request.query_params.get("q", "").strip()[:80]

        if len(query) < 2:
            return Response({"results": []})

        try:
            results = search_locations(query)
        except GeocodingServiceError:
            return Response(
                {
                    "results": [],
                    "error": (
                        "Location service is temporarily unavailable. "
                        "Please try again."
                    ),
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        return Response({"results": results})

