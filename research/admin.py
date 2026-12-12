from django.contrib import admin

from .models import ResearchRun, ResearchFinding, ResearchSource


class ArchiveAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ResearchRun)
class RunAdmin(ArchiveAdmin):
    list_display = [
        "pipeline",
        "started_at",
        "finished_at",
        "status",
        "cost_usd",
        "error_type",
    ]
    list_filter = ["pipeline", "status"]


@admin.register(ResearchFinding)
class FindingAdmin(ArchiveAdmin):
    list_display = ["title", "run", "score", "selected"]
    list_filter = ["run__pipeline", "selected"]
    search_fields = ["title", "source__identifier"]
    list_select_related = ["run"]


@admin.register(ResearchSource)
class SourceAdmin(ArchiveAdmin):
    list_display = ["title", "kind", "identifier"]
    list_filter = ["kind"]
    search_fields = ["title", "identifier"]
