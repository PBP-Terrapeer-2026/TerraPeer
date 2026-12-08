"""Garden Journal: gunakan kepemilikan Plant dan simpan snapshot nama tanaman."""
import calendar
from datetime import date, timedelta

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.html import strip_tags
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from my_plants.models import Plant
from .models import GardenJournalEntry


class JournalEntrySerializer(serializers.ModelSerializer):
    plant = serializers.PrimaryKeyRelatedField(queryset=Plant.objects.none())
    plant_species = serializers.SerializerMethodField()
    plant_stage = serializers.SerializerMethodField()
    entry_type_display = serializers.CharField(
        source="get_entry_type_display", read_only=True
    )
    condition_display = serializers.CharField(
        source="get_condition_display", read_only=True
    )

    class Meta:
        model = GardenJournalEntry
        fields = (
            "id",
            "plant",
            "plant_name",
            "plant_species",
            "plant_stage",
            "entry_date",
            "entry_type",
            "entry_type_display",
            "title",
            "notes",
            "condition",
            "condition_display",
            "harvest_quantity",
            "harvest_unit",
            "weather_condition",
            "weather_summary",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "plant_name",
            "plant_species",
            "plant_stage",
            "entry_type_display",
            "condition_display",
            "created_at",
            "updated_at",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            self.fields["plant"].queryset = Plant.objects.for_user(request.user)

    def get_plant_species(self, obj) -> str:
        return obj.plant.species_name if obj.plant_id else ""

    def get_plant_stage(self, obj) -> str:
        return obj.plant.growth_stage if obj.plant_id else ""

    def validate_title(self, value):
        cleaned = strip_tags(value).strip()
        if not cleaned:
            raise serializers.ValidationError("Title cannot be blank.")
        return cleaned

    def validate_notes(self, value):
        cleaned = strip_tags(value).strip()
        if not cleaned:
            raise serializers.ValidationError("Notes cannot be blank.")
        return cleaned

    def validate_weather_summary(self, value):
        return strip_tags(value).strip()

    def validate_harvest_unit(self, value):
        return strip_tags(value).strip()

    def validate(self, attrs):
        entry_type = attrs.get(
            "entry_type", getattr(self.instance, "entry_type", "growth")
        )
        quantity = attrs.get(
            "harvest_quantity", getattr(self.instance, "harvest_quantity", None)
        )
        if entry_type == "harvest":
            if quantity is None or quantity < 0:
                raise serializers.ValidationError(
                    {
                        "harvest_quantity": (
                            "A nonnegative quantity is required for harvest."
                        )
                    }
                )
        else:
            attrs["harvest_quantity"] = None
            attrs["harvest_unit"] = ""
        return attrs


ORDERING_FIELDS = {
    "-entry_date": ("-entry_date", "-created_at", "-pk"),
    "entry_date": ("entry_date", "created_at", "pk"),
    "-created_at": ("-created_at", "-pk"),
    "created_at": ("created_at", "pk"),
}

PERIOD_DAYS = {
    "1m": 30,
    "3m": 90,
    "6m": 180,
}

LIST_PARAMETERS = [
    OpenApiParameter(
        "search",
        OpenApiTypes.STR,
        description="Case-insensitive match on plant name, title, notes, or weather summary.",
    ),
    OpenApiParameter(
        "plant",
        OpenApiTypes.STR,
        description="Filter by plant ID (integer) or exact plant name.",
    ),
    OpenApiParameter(
        "entry_type",
        OpenApiTypes.STR,
        enum=[choice for choice, _ in GardenJournalEntry.ENTRY_TYPE_CHOICES],
        description="Filter by milestone / event type.",
    ),
    OpenApiParameter(
        "condition",
        OpenApiTypes.STR,
        enum=[choice for choice, _ in GardenJournalEntry.CONDITION_CHOICES],
        description="Filter by recorded plant condition.",
    ),
    OpenApiParameter(
        "period",
        OpenApiTypes.STR,
        enum=["1m", "3m", "6m", "all"],
        description="Filter entries within the last 30 days, 3 months, 6 months, or all time.",
    ),
    OpenApiParameter(
        "month",
        OpenApiTypes.STR,
        description="Filter entries within a specific YYYY-MM month.",
    ),
    OpenApiParameter(
        "ordering",
        OpenApiTypes.STR,
        enum=list(ORDERING_FIELDS),
        description="Sort order (default `-entry_date`).",
    ),
]


@extend_schema_view(
    list=extend_schema(
        tags=["journal-entries"],
        summary="List journal entries",
        parameters=LIST_PARAMETERS,
    ),
    retrieve=extend_schema(tags=["journal-entries"], summary="Journal entry detail"),
    create=extend_schema(tags=["journal-entries"], summary="Create a journal entry"),
    update=extend_schema(tags=["journal-entries"], summary="Update a journal entry"),
    partial_update=extend_schema(
        tags=["journal-entries"], summary="Partially update a journal entry"
    ),
    destroy=extend_schema(tags=["journal-entries"], summary="Delete a journal entry"),
)
class JournalEntryViewSet(viewsets.ModelViewSet):
    serializer_class = JournalEntrySerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return GardenJournalEntry.objects.none()

        queryset = GardenJournalEntry.objects.filter(
            user=self.request.user
        ).select_related("plant")

        if self.action != "list":
            return queryset

        params = self.request.query_params
        search = params.get("search", "").strip()
        if search:
            queryset = queryset.filter(
                Q(plant_name__icontains=search)
                | Q(title__icontains=search)
                | Q(notes__icontains=search)
                | Q(weather_summary__icontains=search)
            )

        plant_param = params.get("plant", "").strip()
        if plant_param:
            if plant_param.isdigit():
                queryset = queryset.filter(plant_id=int(plant_param))
            else:
                queryset = queryset.filter(plant_name=plant_param)

        entry_type = params.get("entry_type", "").strip()
        valid_entry_types = {v for v, _ in GardenJournalEntry.ENTRY_TYPE_CHOICES}
        if entry_type in valid_entry_types:
            queryset = queryset.filter(entry_type=entry_type)

        condition = params.get("condition", "").strip()
        valid_conditions = {v for v, _ in GardenJournalEntry.CONDITION_CHOICES}
        if condition in valid_conditions:
            queryset = queryset.filter(condition=condition)

        period = params.get("period", "").strip()
        if period in PERIOD_DAYS:
            start_date = timezone.localdate() - timedelta(days=PERIOD_DAYS[period])
            queryset = queryset.filter(entry_date__gte=start_date)

        month_param = params.get("month", "").strip()
        if len(month_param) == 7 and month_param[4] == "-":
            try:
                month_start = date.fromisoformat(f"{month_param}-01")
                next_month_start = (
                    month_start.replace(day=28) + timedelta(days=4)
                ).replace(day=1)
                queryset = queryset.filter(
                    entry_date__gte=month_start,
                    entry_date__lt=next_month_start,
                )
            except ValueError:
                pass

        ordering = ORDERING_FIELDS.get(params.get("ordering", "").strip())
        if ordering:
            queryset = queryset.order_by(*ordering)

        return queryset

    def perform_create(self, serializer):
        plant = serializer.validated_data["plant"]
        serializer.save(user=self.request.user, plant_name=plant.name)

    def perform_update(self, serializer):
        plant = serializer.validated_data.get("plant", serializer.instance.plant)
        if plant is None:
            raise serializers.ValidationError(
                {"plant": "Select a plant owned by this account."}
            )
        serializer.save(plant_name=plant.name)

    @extend_schema(
        tags=["journal-entries"],
        summary="Monthly garden journal evaluation",
        parameters=[
            OpenApiParameter(
                "month",
                OpenApiTypes.STR,
                description="Month to evaluate in YYYY-MM format (defaults to current month).",
            )
        ],
    )
    @action(detail=False, methods=["get"])
    def evaluation(self, request):
        today = timezone.localdate()
        current_month = today.replace(day=1)
        requested_month = request.query_params.get(
            "month", current_month.strftime("%Y-%m")
        ).strip()

        try:
            month_start = date.fromisoformat(f"{requested_month}-01")
        except ValueError:
            month_start = current_month

        next_month_start = (
            month_start.replace(day=28) + timedelta(days=4)
        ).replace(day=1)

        month_entries = GardenJournalEntry.objects.filter(
            user=request.user,
            entry_date__gte=month_start,
            entry_date__lt=next_month_start,
        ).order_by("-entry_date", "-created_at")

        total_entries = month_entries.count()
        harvest_count = month_entries.filter(entry_type="harvest").count()
        problem_count = month_entries.filter(entry_type="issue").count()
        growth_count = month_entries.filter(entry_type="growth").count()
        flowering_count = month_entries.filter(entry_type="flowering").count()
        plant_count = (
            month_entries.order_by().values("plant_name").distinct().count()
        )

        plant_summary = list(
            month_entries.order_by()
            .values("plant_name")
            .annotate(
                entry_count=Count("pk"),
                harvest_count=Count("pk", filter=Q(entry_type="harvest")),
                issue_count=Count("pk", filter=Q(entry_type="issue")),
            )
            .order_by("plant_name")
        )

        first_weekday, days_in_month = calendar.monthrange(
            month_start.year, month_start.month
        )
        week_count = (first_weekday + days_in_month + 6) // 7
        weekly_activity = [
            {"label": f"Week {index + 1}", "count": 0, "bar_height": 0}
            for index in range(week_count)
        ]
        for entry in month_entries:
            week_index = (entry.entry_date.day - 1 + first_weekday) // 7
            weekly_activity[week_index]["count"] += 1
        max_week = max((w["count"] for w in weekly_activity), default=0)
        for week in weekly_activity:
            if max_week:
                week["bar_height"] = round(week["count"] / max_week * 100)

        what_went_well = []
        if total_entries:
            what_went_well.append(
                f"You recorded {total_entries} journal entries this month."
            )
        if growth_count or flowering_count:
            what_went_well.append(
                f"You recorded {growth_count} growth and {flowering_count} flowering entries."
            )
        if harvest_count:
            what_went_well.append(
                f"You recorded {harvest_count} harvest entries."
            )
        if not what_went_well:
            what_went_well.append(
                "No journal activity has been recorded for this month yet."
            )

        next_month_suggestions = []
        if problem_count:
            next_month_suggestions.append(
                f"Review the {problem_count} problem entries and record any changes in plant condition."
            )
        if harvest_count:
            next_month_suggestions.append(
                "Continue recording harvest quantities and units to compare future harvests."
            )
        if not next_month_suggestions:
            next_month_suggestions.append(
                "Record growth, flowering, harvests, or problems you observe during the next month."
            )

        return Response(
            {
                "month": month_start.strftime("%Y-%m"),
                "month_label": month_start.strftime("%B %Y"),
                "total_entries": total_entries,
                "harvest_count": harvest_count,
                "problem_count": problem_count,
                "growth_count": growth_count,
                "flowering_count": flowering_count,
                "plant_count": plant_count,
                "weekly_activity": weekly_activity,
                "plant_summary": plant_summary,
                "what_went_well": what_went_well,
                "next_month_suggestions": next_month_suggestions,
            }
        )
