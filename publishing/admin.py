from functools import partial

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html

from blog.utils import render_markdown
from .models import DigestRevision, VisualExplainer
from .revisions import apply_snapshot, restore, review


class ExplainerInline(admin.TabularInline):
    model = VisualExplainer
    extra = 0
    can_delete = False
    readonly_fields = ("anchor", "spec")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(DigestRevision)
class RevisionAdmin(admin.ModelAdmin):
    list_display = ("__str__", "state", "created_at", "reviewer", "preview_link")
    list_filter = ("state", "digest__series")
    list_select_related = ("digest__series", "reviewer")
    search_fields = ("digest__title", "digest__external_id")
    readonly_fields = (
        "preview_link",
        "digest",
        "state",
        "run",
        "snapshot",
        "reviewer",
        "reviewed_at",
        "created_at",
    )
    inlines = (ExplainerInline,)
    actions = ("approve_revision", "reject_revision", "restore_revision")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [
            path(
                "<int:pk>/preview/",
                self.admin_site.admin_view(self.preview),
                name="publishing_digestrevision_preview",
            )
        ] + super().get_urls()

    @admin.display(description="Preview")
    def preview_link(self, obj):
        return format_html(
            '<a href="{}">Preview revision</a>',
            reverse("admin:publishing_digestrevision_preview", args=[obj.pk]),
        )

    def preview(self, request, pk):
        rev = get_object_or_404(
            DigestRevision.objects.select_related("digest__series"), pk=pk
        )
        if not self.has_view_permission(request, rev) or not request.user.has_perm(
            "blog.view_digest"
        ):
            raise PermissionDenied
        digest = rev.digest
        apply_snapshot(digest, rev.snapshot)
        return render(
            request,
            "blog/digest_detail.html",
            {
                "revision": rev,
                "digest": digest,
                "payload": digest.payload_json,
                "content_html": (
                    render_markdown(digest.body_md) if not digest.payload_json else ""
                ),
                "preview_tags": rev.snapshot["tags"],
            },
        )

    def decide(self, request, queryset, act, done):
        if not request.user.has_perm("blog.change_digest"):
            raise PermissionDenied
        if queryset.count() != 1:
            self.message_user(request, "Select one revision at a time.", messages.ERROR)
            return
        try:
            act(queryset.get(), request.user)
        except ValueError as exc:
            self.message_user(request, str(exc), messages.ERROR)
            return
        self.message_user(request, done)

    @admin.action(
        description="Approve and publish reviewed revision", permissions=["change"]
    )
    def approve_revision(self, request, queryset):
        self.decide(
            request, queryset, partial(review, approve=True), "Revision published."
        )

    @admin.action(description="Reject revision", permissions=["change"])
    def reject_revision(self, request, queryset):
        self.decide(
            request, queryset, partial(review, approve=False), "Revision rejected."
        )

    @admin.action(description="Restore this published version", permissions=["change"])
    def restore_revision(self, request, queryset):
        self.decide(request, queryset, restore, "Earlier version restored.")
