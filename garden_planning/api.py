"""Garden Planning: awalnya CRUD Plan; PlanPlant/Pot untuk fase setelah checkpoint."""
import random

from django.db import transaction
from rest_framework import serializers, status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Plan, Plant
from .views import (
    build_perenual_filters,
    clean_perenual_text,
    fetch_plant_details_from_perenual,
    fetch_plants_from_perenual,
    first_description_sentence,
    get_or_cache_plant,
    recommend_pot,
)


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Plan
        fields = (
            "id", "name", "status", "location_name", "latitude", "longitude",
            "environment_profile", "is_draft", "created_at",
        )
        read_only_fields = ("id", "created_at")

    def validate_latitude(self, value):
        if not -90 <= value <= 90:
            raise serializers.ValidationError("Latitude must be between -90 and 90.")
        return value

    def validate_longitude(self, value):
        if not -180 <= value <= 180:
            raise serializers.ValidationError("Longitude must be between -180 and 180.")
        return value


class PlanViewSet(viewsets.ModelViewSet):
    serializer_class = PlanSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Plan.objects.filter(owner=self.request.user)

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


class PlantRecommendationSerializer(serializers.Serializer):
    avg_rain_mm = serializers.FloatField(min_value=0)
    avg_temp_c = serializers.FloatField()
    avg_radiation = serializers.FloatField(min_value=0)
    avg_humidity = serializers.FloatField(min_value=0, max_value=100)


class PlantRecommendationView(APIView):
    """Return plant recommendations for a mobile client's local weather profile."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PlantRecommendationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        profile = serializer.validated_data
        filters = build_perenual_filters(profile)
        raw_plants = []
        seen_ids = set()
        for page in range(1, 4):
            for candidate in fetch_plants_from_perenual(
                watering=filters["watering"],
                sunlight=filters["sunlight"],
                page=page,
            ) or []:
                try:
                    candidate_id = int(candidate.get("id"))
                except (AttributeError, TypeError, ValueError):
                    continue
                if candidate_id > 0 and candidate_id not in seen_ids:
                    seen_ids.add(candidate_id)
                    raw_plants.append(candidate)

        random.shuffle(raw_plants)
        plants = []
        for candidate in raw_plants[:10]:
            try:
                with transaction.atomic():
                    plant = get_or_cache_plant(candidate)
                    description = first_description_sentence(plant.description)
                    if not description and plant.perenual_id:
                        details = fetch_plant_details_from_perenual(plant.perenual_id)
                        full_description = clean_perenual_text(details.get("description"))
                        description = first_description_sentence(full_description)
                        if full_description and plant.description != full_description:
                            plant.description = full_description
                            plant.save(update_fields=["description"])
                    plants.append({
                        "id": plant.pk,
                        "name": plant.name,
                        "watering": plant.watering,
                        "sunlight": plant.sunlight,
                        "description": description or "Plant description is not available.",
                        "image_url": plant.image_url,
                    })
            except Exception:
                continue

        if not plants:
            suggestions = [
                ("Kemangi", "average", ["part_sun", "full_sun"], "Bumbu dapur dan menarik penyerbuk"),
                ("Cabai", "average", ["full_sun"], "Bahan pangan dan bumbu dapur"),
                ("Lidah mertua", "minimum", ["part_sun", "part_shade"], "Tanaman hias yang tahan kering"),
                ("Kangkung", "frequent", ["full_sun", "part_sun"], "Sayuran daun untuk konsumsi"),
            ]
            cached = list(Plant.objects.filter(perenual_id__isnull=True).order_by("name")[:10])
            if not cached:
                cached = [
                    Plant.objects.get_or_create(
                        name=name,
                        perenual_id=None,
                        defaults={"watering": water, "sunlight": sun, "benefit": benefit},
                    )[0]
                    for name, water, sun, benefit in suggestions
                ]
            plants = [{
                "id": plant.pk,
                "name": plant.name,
                "watering": plant.watering,
                "sunlight": plant.sunlight,
                "description": first_description_sentence(plant.description or plant.benefit)
                or "Deskripsi tanaman belum tersedia.",
                "image_url": plant.image_url,
            } for plant in cached]
            random.shuffle(plants)

        return Response({
            "filters": filters,
            "plants": plants,
            "pot": recommend_pot(profile),
        }, status=status.HTTP_200_OK)
