"""Plant Care: tugas hanya untuk Plant milik user dan hanya pending yang bisa diedit."""
from datetime import timedelta

from django.db.models import Case, IntegerField, Q, Value, When
from django.shortcuts import get_object_or_404
from django.utils.html import strip_tags
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from garden_setup.models import GrowingSpace
from my_plants.models import Plant

from .integration import plant_space, plant_today, plants_for
from .models import CareTask, PlantCareSpace
from .services import UndoCompletionConflict, complete_task, undo_completion
from .weather import ForecastUnavailable, forecast


def _serialize_space(space):
    if space is None:
        return None
    return {
        "id": space.pk,
        "name": space.name,
        "city": space.city,
        "region": space.region,
        "country": space.country,
        "timezone": space.timezone,
    }


def _plant_date_filter(plants, lookup):
    """Match due_date against each plant's own local date."""
    grouped = {}
    for plant in plants:
        grouped.setdefault(plant_today(plant), []).append(plant.pk)
    if not grouped:
        return Q(pk__in=[])
    combined = Q()
    for local_today, plant_ids in grouped.items():
        combined |= Q(plant_id__in=plant_ids, **{lookup: local_today})
    return combined


class CareTaskSerializer(serializers.ModelSerializer):
    plant = serializers.PrimaryKeyRelatedField(queryset=Plant.objects.none())
    plant_name = serializers.CharField(source="plant.name", read_only=True)
    plant_species = serializers.CharField(source="plant.species_name", read_only=True)
    plant_status = serializers.CharField(source="plant.status", read_only=True)
    overdue = serializers.BooleanField(read_only=True)
    repeat_label = serializers.CharField(read_only=True)

    class Meta:
        model = CareTask
        fields = (
            "id",
            "plant",
            "plant_name",
            "plant_species",
            "plant_status",
            "title",
            "action_type",
            "due_date",
            "repeat_every",
            "repeat_label",
            "instructions",
            "status",
            "overdue",
            "completed_at",
        )
        read_only_fields = (
            "id",
            "plant_name",
            "plant_species",
            "plant_status",
            "repeat_label",
            "status",
            "overdue",
            "completed_at",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            self.fields["plant"].queryset = Plant.objects.for_user(request.user).active()
        # Saat edit tugas pending, tanaman asal boleh tetap dipakai bahkan jika sudah finished.
        if isinstance(self.instance, CareTask) and self.instance.plant_id:
            self.fields["plant"].queryset = (
                Plant.objects.filter(pk=self.instance.plant_id)
                | self.fields["plant"].queryset
            )

    def validate_title(self, value):
        cleaned = strip_tags(value).strip()
        if not cleaned:
            raise serializers.ValidationError("Title cannot be blank.")
        return cleaned

    def validate_instructions(self, value):
        return strip_tags(value)

    def validate(self, attrs):
        due_date = attrs.get("due_date", getattr(self.instance, "due_date", None))
        repeat_every = attrs.get(
            "repeat_every", getattr(self.instance, "repeat_every", None)
        )
        if repeat_every and due_date:
            try:
                due_date + timedelta(days=repeat_every)
            except OverflowError:
                raise serializers.ValidationError(
                    {"repeat_every": "This interval exceeds the supported calendar range."}
                )
        return attrs


class CareSpaceAssignmentSerializer(serializers.Serializer):
    plant = serializers.IntegerField()
    growing_space = serializers.IntegerField(required=False, allow_null=True)


LIST_PARAMETERS = [
    OpenApiParameter(
        "plant",
        OpenApiTypes.INT,
        description="Filter tasks for a specific owned plant ID.",
    ),
    OpenApiParameter(
        "status",
        OpenApiTypes.STR,
        enum=["Pending", "Completed"],
        description="Filter by task status.",
    ),
    OpenApiParameter(
        "action_type",
        OpenApiTypes.STR,
        enum=[choice for choice, _ in CareTask.ACTIONS],
        description="Filter by care action type.",
    ),
    OpenApiParameter(
        "search",
        OpenApiTypes.STR,
        description="Case-insensitive match on title, instructions, or plant name.",
    ),
    OpenApiParameter(
        "overdue",
        OpenApiTypes.STR,
        enum=["1", "true"],
        description="When `1` or `true`, return only overdue pending tasks.",
    ),
    OpenApiParameter(
        "time",
        OpenApiTypes.STR,
        enum=["today", "upcoming"],
        description="Filter pending/completed tasks due today or in the future.",
    ),
]


@extend_schema_view(
    list=extend_schema(
        tags=["plant-care"], summary="List care tasks", parameters=LIST_PARAMETERS
    ),
    retrieve=extend_schema(tags=["plant-care"], summary="Care task detail"),
    create=extend_schema(tags=["plant-care"], summary="Create a care task"),
    update=extend_schema(tags=["plant-care"], summary="Edit a pending care task"),
    partial_update=extend_schema(
        tags=["plant-care"], summary="Partially edit a pending care task"
    ),
    destroy=extend_schema(tags=["plant-care"], summary="Delete a care task"),
)
class CareTaskViewSet(viewsets.ModelViewSet):
    serializer_class = CareTaskSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return CareTask.objects.none()
        queryset = CareTask.objects.filter(
            plant__owner=self.request.user, plant__isnull=False
        ).select_related("plant__care_location__growing_space")
        if self.action == "list":
            params = self.request.query_params
            plant_param = params.get("plant", "").strip()
            selected_plant = None
            if plant_param:
                try:
                    plant_id = int(plant_param)
                except ValueError:
                    return queryset.none()
                queryset = queryset.filter(plant_id=plant_id)
                selected_plant = plants_for(self.request.user).filter(pk=plant_id).first()

            status_param = params.get("status", "").strip()
            if status_param in ("Pending", "Completed"):
                queryset = queryset.filter(status=status_param)

            action_param = params.get("action_type", "").strip()
            if action_param in dict(CareTask.ACTIONS):
                queryset = queryset.filter(action_type=action_param)

            search = params.get("search", "").strip()
            if search:
                queryset = queryset.filter(
                    Q(title__icontains=search)
                    | Q(instructions__icontains=search)
                    | Q(plant__name__icontains=search)
                )

            overdue_param = params.get("overdue", "").strip().lower()
            time_param = params.get("time", "").strip().lower()

            if selected_plant is not None:
                today = plant_today(selected_plant)
                if overdue_param in ("1", "true"):
                    queryset = queryset.filter(status="Pending", due_date__lt=today)
                if time_param == "today":
                    queryset = queryset.filter(due_date=today)
                elif time_param == "upcoming":
                    queryset = queryset.filter(due_date__gt=today)
            elif overdue_param in ("1", "true") or time_param in ("today", "upcoming"):
                user_plants = list(plants_for(self.request.user))
                if overdue_param in ("1", "true"):
                    queryset = queryset.filter(status="Pending").filter(
                        _plant_date_filter(user_plants, "due_date__lt")
                    )
                if time_param == "today":
                    queryset = queryset.filter(_plant_date_filter(user_plants, "due_date"))
                elif time_param == "upcoming":
                    queryset = queryset.filter(
                        _plant_date_filter(user_plants, "due_date__gt")
                    )

        return queryset.annotate(
            status_order=Case(
                When(status="Pending", then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        ).order_by("status_order", "due_date", "pk")

    def perform_update(self, serializer):
        if serializer.instance.status == "Completed":
            raise serializers.ValidationError({"detail": "Completed tasks cannot be edited."})
        serializer.save()

    @extend_schema(
        tags=["plant-care"],
        summary="Mark a pending care task as completed",
        request=None,
    )
    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        task = self.get_object()
        try:
            task, following, changed = complete_task(task.pk, request.user)
        except (CareTask.DoesNotExist, OverflowError):
            return Response(
                {"detail": "Task could not be completed."},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(
            {
                "completed": changed,
                "next_id": following.pk if following else None,
                "task": self.get_serializer(task).data,
            }
        )

    @extend_schema(
        tags=["plant-care"],
        summary="Undo completion of a care task",
        request=None,
    )
    @action(detail=True, methods=["post"])
    def undo(self, request, pk=None):
        task = self.get_object()
        try:
            task, changed = undo_completion(task.pk, request.user)
        except (CareTask.DoesNotExist, UndoCompletionConflict, OverflowError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        return Response(
            {
                "undone": changed,
                "task": self.get_serializer(task).data,
            }
        )

    @extend_schema(
        tags=["plant-care"],
        summary="Get 4-day care weather forecast for a plant",
        parameters=[
            OpenApiParameter(
                "plant",
                OpenApiTypes.INT,
                required=True,
                description="Owned plant ID.",
            )
        ],
    )
    @action(detail=False, methods=["get"])
    def weather(self, request):
        plant_param = request.query_params.get("plant", "").strip()
        try:
            plant_id = int(plant_param)
        except (TypeError, ValueError):
            return Response(
                {"detail": "Provide a valid plant query parameter."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        plant = get_object_or_404(plants_for(request.user), pk=plant_id)
        garden = plant_space(plant)
        serialized_space = _serialize_space(garden)

        try:
            data = forecast(garden)
        except ForecastUnavailable:
            return Response(
                {
                    "detail": "Forecast temporarily unavailable.",
                    "plant_id": plant.pk,
                    "plant_name": plant.name,
                    "space": serialized_space,
                    "state": "error",
                    "demo": False,
                    "days": [],
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        days = [
            {
                "date": day["date"].isoformat(),
                "low": day["low"],
                "high": day["high"],
                "rain": day["rain"],
                "mm": day["mm"],
                "label": day["label"],
                "style": day["style"],
                "icon": day["icon"],
            }
            for day in data.get("days", [])
        ]
        return Response(
            {
                "plant_id": plant.pk,
                "plant_name": plant.name,
                "space": serialized_space,
                "state": data["state"],
                "demo": data.get("demo", False),
                "days": days,
            }
        )

    @extend_schema(
        tags=["plant-care"],
        summary="Assign or clear the growing space used for plant care weather",
        request=CareSpaceAssignmentSerializer,
    )
    @action(detail=False, methods=["post"])
    def space(self, request):
        serializer = CareSpaceAssignmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        plant = get_object_or_404(
            Plant.objects.for_user(request.user),
            pk=serializer.validated_data["plant"],
        )
        space_id = serializer.validated_data.get("growing_space")
        growing_space = None
        if space_id is not None:
            growing_space = GrowingSpace.objects.filter(
                pk=space_id, user=request.user
            ).first()
            if growing_space is None:
                return Response(
                    {"growing_space": ["Choose a growing space owned by this account."]},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        PlantCareSpace.objects.update_or_create(
            plant=plant,
            defaults={"growing_space": growing_space},
        )
        return Response({"plant": plant.pk, "space": _serialize_space(growing_space)})
