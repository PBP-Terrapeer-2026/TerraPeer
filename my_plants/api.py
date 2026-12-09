"""My Plants REST API for the Flutter app (/api/v1/my-plants/).

Everything the web module does is available here with token authentication:
plant CRUD with search and filters, growth-stage changes (a new stage needs a
photo, exactly like on the website), the photo diary, daily check-ins, the
growing recap, dashboard stats, bulk delete and the Perenual species lookup.

Every query starts from ``Plant.objects.for_user(request.user)``, so another
account's plant, photo or check-in is always a 404.
"""
from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from django.core.exceptions import ValidationError as DjangoValidationError

from .models import Plant, PlantCheckIn, PlantPhoto
from .photos import process_photo
from .services import CatalogUnavailable, search_species

MAX_BULK = 50


# --- helpers -----------------------------------------------------------------

def _processed_photo(upload, field="photo"):
    """Validate an uploaded image with the same rules as the website (5 MB, real type, EXIF removed)."""
    try:
        return process_photo(upload)
    except DjangoValidationError as exc:
        raise DRFValidationError({field: exc.messages}) from exc


def _save_photo(plant, processed, kind, caption=""):
    data, width, height = processed
    return PlantPhoto.objects.create(
        plant=plant, image=data, width=width, height=height,
        stage=plant.growth_stage, kind=kind, caption=caption or "",
    )


def _photo_url(request, plant_id, photo_id):
    return request.build_absolute_uri(f"/api/v1/my-plants/{plant_id}/photos/{photo_id}/image/")


def _latest_photo_id():
    return Subquery(PlantPhoto.objects.filter(plant=OuterRef("pk")).order_by("-created_at", "-pk").values("pk")[:1])


def _latest_condition():
    return Subquery(PlantCheckIn.objects.filter(plant=OuterRef("pk")).order_by("-created_at", "-pk").values("condition")[:1])


def _annotated(queryset):
    """One query for a whole list: cover photo, latest check-in and counts come from subqueries."""
    return queryset.annotate(
        cover_photo_id=_latest_photo_id(),
        latest_condition=_latest_condition(),
        photo_count=Count("photos", distinct=True),
        check_in_count=Count("check_ins", distinct=True),
    )


# --- serializers -------------------------------------------------------------

class PlantPhotoSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()
    stage_label = serializers.CharField(source="get_stage_display", read_only=True)
    day = serializers.IntegerField(source="day_number", read_only=True)

    class Meta:
        model = PlantPhoto
        fields = ("id", "url", "stage", "stage_label", "kind", "caption", "day", "width", "height", "created_at")
        read_only_fields = fields

    def get_url(self, photo) -> str:
        return _photo_url(self.context["request"], photo.plant_id, photo.pk)


class PhotoUploadSerializer(serializers.Serializer):
    photo = serializers.ImageField()
    caption = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class CheckInSerializer(serializers.ModelSerializer):
    condition_label = serializers.CharField(source="get_condition_display", read_only=True)
    needs_attention = serializers.BooleanField(read_only=True)

    class Meta:
        model = PlantCheckIn
        fields = ("id", "condition", "condition_label", "needs_attention", "note", "checked_on", "created_at")
        read_only_fields = ("id", "condition_label", "needs_attention", "checked_on", "created_at")

    def validate_note(self, value):
        return value.strip()


class MyPlantSerializer(serializers.ModelSerializer):
    status = serializers.CharField(read_only=True)
    days_growing = serializers.IntegerField(read_only=True)
    growth_stage_label = serializers.CharField(source="get_growth_stage_display", read_only=True)
    cover_photo_url = serializers.SerializerMethodField()
    latest_condition = serializers.SerializerMethodField()
    photo_count = serializers.SerializerMethodField()
    check_in_count = serializers.SerializerMethodField()
    photo = serializers.ImageField(
        write_only=True, required=False,
        help_text="Optional first photo when adding a plant (multipart/form-data).",
    )

    class Meta:
        model = Plant
        fields = (
            "id", "name", "species_name", "planted_on", "growth_stage", "growth_stage_label", "status",
            "days_growing", "notes", "perenual_species_id", "cover_photo_url", "latest_condition",
            "photo_count", "check_in_count", "photo", "created_at", "updated_at",
        )
        # Stage changes go through POST /stage/, which requires a photo of the new stage.
        read_only_fields = ("id", "growth_stage", "status", "days_growing", "created_at", "updated_at")

    def _annotation(self, plant, name, fallback):
        return getattr(plant, name) if hasattr(plant, name) else fallback()

    def get_cover_photo_url(self, plant) -> str | None:
        photo_id = self._annotation(
            plant, "cover_photo_id",
            lambda: plant.photos.order_by("-created_at", "-pk").values_list("pk", flat=True).first(),
        )
        return _photo_url(self.context["request"], plant.pk, photo_id) if photo_id else None

    def get_latest_condition(self, plant) -> str | None:
        return self._annotation(
            plant, "latest_condition",
            lambda: plant.check_ins.order_by("-created_at", "-pk").values_list("condition", flat=True).first(),
        )

    def get_photo_count(self, plant) -> int:
        return self._annotation(plant, "photo_count", plant.photos.count)

    def get_check_in_count(self, plant) -> int:
        return self._annotation(plant, "check_in_count", plant.check_ins.count)

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Plant name cannot be blank.")
        return value

    def validate_species_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Species name cannot be blank.")
        return value

    def validate_planted_on(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError("Planting date cannot be in the future.")
        return value

    def validate_notes(self, value):
        return value.strip()

    def validate_photo(self, upload):
        self.context["processed_photo"] = _processed_photo(upload)
        return upload

    def create(self, validated_data):
        validated_data.pop("photo", None)
        with transaction.atomic():
            plant = super().create(validated_data)
            processed = self.context.get("processed_photo")
            if processed:
                _save_photo(plant, processed, PlantPhoto.Kind.START)
        return plant

    def update(self, instance, validated_data):
        validated_data.pop("photo", None)
        with transaction.atomic():
            plant = super().update(instance, validated_data)
            processed = self.context.get("processed_photo")
            if processed:
                _save_photo(plant, processed, PlantPhoto.Kind.PROGRESS)
        return plant


class StageChangeSerializer(serializers.Serializer):
    growth_stage = serializers.ChoiceField(choices=Plant.Stage.choices)
    photo = serializers.ImageField(required=False)
    caption = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        plant = self.context["plant"]
        if attrs["growth_stage"] != plant.growth_stage and not attrs.get("photo"):
            raise serializers.ValidationError({"photo": ["Add a photo of the plant at its new stage."]})
        if attrs.get("photo"):
            attrs["processed_photo"] = _processed_photo(attrs["photo"])
        return attrs


class BulkDeleteSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), min_length=1, max_length=MAX_BULK)


# --- list filters --------------------------------------------------------------

ORDERING_FIELDS = {
    "name": ("name", "-pk"),
    "-name": ("-name", "-pk"),
    "planted_on": ("planted_on", "pk"),
    "-planted_on": ("-planted_on", "-pk"),
    "created_at": ("created_at", "pk"),
    "-created_at": ("-created_at", "-pk"),
}

LIST_PARAMETERS = [
    OpenApiParameter("search", OpenApiTypes.STR, description="Case-insensitive match on plant name or species name."),
    OpenApiParameter("status", OpenApiTypes.STR, enum=["active", "finished"],
                     description="`active` = every stage except Finished."),
    OpenApiParameter("stage", OpenApiTypes.STR, enum=list(Plant.Stage.values), description="Exact growth stage."),
    OpenApiParameter("health", OpenApiTypes.STR, enum=["attention", "normal", "none"],
                     description="Latest check-in: needs attention, growing normally, or not checked yet."),
    OpenApiParameter("planted_from", OpenApiTypes.DATE, description="Planted on or after this date."),
    OpenApiParameter("planted_to", OpenApiTypes.DATE, description="Planted on or before this date."),
    OpenApiParameter("ordering", OpenApiTypes.STR, enum=list(ORDERING_FIELDS),
                     description="Sort order (default `-created_at`, newest first)."),
]

TAG = ["my-plants"]


def _date_param(params, name):
    value = params.get(name, "").strip()
    if not value:
        return None
    try:
        return serializers.DateField().to_internal_value(value)
    except serializers.ValidationError as exc:
        raise DRFValidationError({name: exc.detail}) from exc


@extend_schema_view(
    list=extend_schema(tags=TAG, summary="List my plants", parameters=LIST_PARAMETERS),
    retrieve=extend_schema(tags=TAG, summary="Plant detail"),
    create=extend_schema(tags=TAG, summary="Add a planted plant (optionally with a first photo)"),
    update=extend_schema(tags=TAG, summary="Edit a plant"),
    partial_update=extend_schema(tags=TAG, summary="Edit some fields of a plant"),
    destroy=extend_schema(
        tags=TAG, summary="Delete a plant",
        description="Returns 409 when the plant still has care tasks or journal entries; mark it Finished instead.",
    ),
)
class MyPlantViewSet(viewsets.ModelViewSet):
    serializer_class = MyPlantSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    throttle_scope = "uploads"

    def get_throttles(self):
        throttles = super().get_throttles()
        # Uploads and other writes share a tighter per-account budget than reads.
        if self.request.method not in ("GET", "HEAD", "OPTIONS"):
            throttles.append(ScopedRateThrottle())
        return throttles

    def owned(self):
        return Plant.objects.for_user(self.request.user)

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # OpenAPI schema generation, no real user
            return Plant.objects.none()
        queryset = _annotated(self.owned())
        if self.action != "list":
            return queryset

        params = self.request.query_params
        search = params.get("search", "").strip()
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(species_name__icontains=search))

        plant_status = params.get("status")
        if plant_status == "active":
            queryset = queryset.active()
        elif plant_status == "finished":
            queryset = queryset.filter(growth_stage=Plant.Stage.FINISHED)

        stage = params.get("stage")
        if stage in Plant.Stage.values:
            queryset = queryset.filter(growth_stage=stage)

        health = params.get("health")
        if health == "attention":
            queryset = queryset.filter(latest_condition__isnull=False).exclude(
                latest_condition=PlantCheckIn.Condition.NORMAL)
        elif health == "normal":
            queryset = queryset.filter(latest_condition=PlantCheckIn.Condition.NORMAL)
        elif health == "none":
            queryset = queryset.filter(latest_condition__isnull=True)

        planted_from = _date_param(params, "planted_from")
        planted_to = _date_param(params, "planted_to")
        if planted_from and planted_to and planted_from > planted_to:
            raise DRFValidationError({"planted_to": ["Must be on or after planted_from."]})
        if planted_from:
            queryset = queryset.filter(planted_on__gte=planted_from)
        if planted_to:
            queryset = queryset.filter(planted_on__lte=planted_to)

        return queryset.order_by(*ORDERING_FIELDS.get(params.get("ordering", ""), ORDERING_FIELDS["-created_at"]))

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)

    def _plant(self, pk):
        return get_object_or_404(self.owned(), pk=pk)

    def _fresh(self, plant):
        return _annotated(self.owned()).get(pk=plant.pk)

    # --- dashboard and bulk actions -------------------------------------------

    @extend_schema(tags=TAG, summary="Counts for the My Plants dashboard")
    @action(detail=False, methods=["get"])
    def stats(self, request):
        owned = self.owned()
        latest = _latest_condition()
        data = owned.annotate(latest_condition=latest).aggregate(
            total=Count("pk"),
            active=Count("pk", filter=~Q(growth_stage=Plant.Stage.FINISHED)),
            growing=Count("pk", filter=Q(growth_stage=Plant.Stage.GROWING)),
            flowering=Count("pk", filter=Q(growth_stage=Plant.Stage.FLOWERING)),
            fruiting=Count("pk", filter=Q(growth_stage=Plant.Stage.FRUITING)),
            harvesting=Count("pk", filter=Q(growth_stage=Plant.Stage.HARVESTING)),
            finished=Count("pk", filter=Q(growth_stage=Plant.Stage.FINISHED)),
            needs_attention=Count("pk", filter=Q(latest_condition__isnull=False)
                                  & ~Q(latest_condition=PlantCheckIn.Condition.NORMAL)),
        )
        return Response(data)

    @extend_schema(
        tags=TAG, summary="Delete several plants at once", request=BulkDeleteSerializer,
        description=f"All or nothing: at most {MAX_BULK} ids, all must be yours, and none may have care tasks "
                    "or journal entries (409).",
    )
    @action(detail=False, methods=["post"], url_path="bulk-delete")
    def bulk_delete(self, request):
        serializer = BulkDeleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ids = set(serializer.validated_data["ids"])
        plants = self.owned().filter(pk__in=ids)
        found = set(plants.values_list("pk", flat=True))
        if found != ids:
            return Response({"detail": "Some plants were not found.", "missing_ids": sorted(ids - found),
                             "status_code": 404}, status=status.HTTP_404_NOT_FOUND)
        with transaction.atomic():
            deleted, _ = plants.delete()  # ProtectedError -> 409 via the API exception handler
        return Response({"deleted_ids": sorted(found)})

    @extend_schema(
        tags=TAG, summary="Search the Perenual plant catalogue",
        parameters=[OpenApiParameter("q", OpenApiTypes.STR, required=True, description="At least 2 characters.")],
        responses={200: OpenApiResponse(description="List of {id, name, scientific_name}"), 503: None},
    )
    @action(detail=False, methods=["get"])
    def species(self, request):
        query = request.query_params.get("q", "").strip()
        if len(query) < 2:
            raise DRFValidationError({"q": ["Type at least 2 characters."]})
        try:
            results = search_species(query[:80])
        except CatalogUnavailable as exc:
            return Response({"detail": str(exc), "status_code": 503}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"results": results})

    # --- growth stage ------------------------------------------------------------

    @extend_schema(
        tags=TAG, summary="Change the growth stage", request={"multipart/form-data": StageChangeSerializer},
        description="A different stage needs a photo of the plant now, like on the website. "
                    "Sending the current stage with a photo just adds a progress photo.",
        responses=MyPlantSerializer,
    )
    @action(detail=True, methods=["post"])
    def stage(self, request, pk=None):
        plant = self._plant(pk)
        serializer = StageChangeSerializer(data=request.data, context={"plant": plant})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        changed = data["growth_stage"] != plant.growth_stage
        with transaction.atomic():
            if changed:
                plant.growth_stage = data["growth_stage"]
                plant.save(update_fields=["growth_stage", "updated_at"])
            photo = None
            if data.get("processed_photo"):
                kind = PlantPhoto.Kind.STAGE if changed else PlantPhoto.Kind.PROGRESS
                photo = _save_photo(plant, data["processed_photo"], kind, data.get("caption", ""))
        body = self.get_serializer(self._fresh(plant)).data
        body["photo_added"] = PlantPhotoSerializer(photo, context={"request": request}).data if photo else None
        return Response(body)

    # --- photos --------------------------------------------------------------------

    @extend_schema(tags=TAG, summary="Photo diary of a plant", responses=PlantPhotoSerializer(many=True),
                   methods=["GET"])
    @extend_schema(tags=TAG, summary="Add a progress photo", request={"multipart/form-data": PhotoUploadSerializer},
                   responses={201: PlantPhotoSerializer}, methods=["POST"])
    @action(detail=True, methods=["get", "post"])
    def photos(self, request, pk=None):
        plant = self._plant(pk)
        if request.method == "GET":
            photos = plant.photos.without_image()
            for photo in photos:
                photo.plant = plant
            return Response(PlantPhotoSerializer(photos, many=True, context={"request": request}).data)
        serializer = PhotoUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        processed = _processed_photo(serializer.validated_data["photo"])
        photo = _save_photo(plant, processed, PlantPhoto.Kind.PROGRESS, serializer.validated_data["caption"])
        return Response(PlantPhotoSerializer(photo, context={"request": request}).data,
                        status=status.HTTP_201_CREATED)

    @extend_schema(tags=TAG, summary="Delete a photo", responses={204: None})
    @action(detail=True, methods=["delete"], url_path=r"photos/(?P<photo_id>\d+)")
    def delete_photo(self, request, pk=None, photo_id=None):
        plant = self._plant(pk)
        get_object_or_404(plant.photos.without_image(), pk=photo_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(tags=TAG, summary="Photo image (JPEG)", responses={(200, "image/jpeg"): OpenApiTypes.BINARY})
    @action(detail=True, methods=["get"], url_path=r"photos/(?P<photo_id>\d+)/image")
    def photo_image(self, request, pk=None, photo_id=None):
        plant = self._plant(pk)
        photo = get_object_or_404(PlantPhoto, pk=photo_id, plant=plant)
        response = HttpResponse(bytes(photo.image), content_type=photo.content_type)
        response["Cache-Control"] = "private, max-age=31536000, immutable"
        return response

    # --- check-ins -----------------------------------------------------------------

    @extend_schema(tags=TAG, summary="Check-ins of a plant (newest first)", responses=CheckInSerializer(many=True),
                   methods=["GET"])
    @extend_schema(tags=TAG, summary="Save today's check-in", request=CheckInSerializer,
                   responses={201: CheckInSerializer, 409: None},
                   description="One check-in per plant per day; a second one returns 409.", methods=["POST"])
    @action(detail=True, methods=["get", "post"], url_path="check-ins")
    def check_ins(self, request, pk=None):
        plant = self._plant(pk)
        if request.method == "GET":
            return Response(CheckInSerializer(plant.check_ins.order_by("-created_at", "-pk"), many=True).data)
        serializer = CheckInSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                check_in = serializer.save(plant=plant, checked_on=timezone.localdate())
        except IntegrityError:
            return Response({"detail": "You already saved a check-in for this plant today.", "status_code": 409},
                            status=status.HTTP_409_CONFLICT)
        return Response(CheckInSerializer(check_in).data, status=status.HTTP_201_CREATED)

    @extend_schema(tags=TAG, summary="Delete a check-in", responses={204: None})
    @action(detail=True, methods=["delete"], url_path=r"check-ins/(?P<check_in_id>\d+)")
    def delete_check_in(self, request, pk=None, check_in_id=None):
        plant = self._plant(pk)
        get_object_or_404(plant.check_ins, pk=check_in_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    # --- recap ---------------------------------------------------------------------

    @extend_schema(tags=TAG, summary="Growing recap: stage durations, photos per stage and check-in health")
    @action(detail=True, methods=["get"])
    def recap(self, request, pk=None):
        from .views import _recap_context  # the website and the app share one recap calculation

        plant = self._plant(pk)
        ctx = _recap_context(plant)
        photo_data = lambda photos: PlantPhotoSerializer(photos, many=True, context={"request": request}).data  # noqa: E731
        return Response({
            "plant": self.get_serializer(self._fresh(plant)).data,
            "finished": ctx["finished"],
            "finished_on": ctx["finished_on"],
            "total_days": ctx["total_days"],
            "stages_reached": ctx["stages_reached"],
            "photo_count": len(ctx["photos"]),
            "segments": [{k: s[k] for k in ("stage", "label", "start", "days")} for s in ctx["segments"]],
            "longest_stage": ({k: ctx["longest"][k] for k in ("stage", "label", "days")} if ctx["longest"] else None),
            "chapters": [{"stage": c["stage"], "label": c["label"], "start": c["start"], "day": c["day"],
                          "photos": photo_data(c["photos"])} for c in ctx["chapters"]],
            "first_photo": photo_data([ctx["first_photo"]])[0] if ctx["first_photo"] else None,
            "last_photo": photo_data([ctx["last_photo"]])[0] if ctx["last_photo"] else None,
            "check_in_total": ctx["check_in_total"],
            "healthy_pct": ctx["healthy_pct"],
            "conditions": [{"value": r["value"], "label": r["label"], "count": r["count"]}
                           for r in ctx["condition_rows"]],
        })
