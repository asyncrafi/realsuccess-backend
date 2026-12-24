from rest_framework import generics, status, permissions, filters
from django_filters.rest_framework import DjangoFilterBackend
from apps.core.utils.mixins import BaseResponseMixin
from .models import Announcement, AnnouncementAttachment, AnnouncementRead
from .serializers import (
    AnnouncementSerializer,
    AnnouncementDetailSerializer,
    AnnouncementAttachmentSerializer,
)


class AnnouncementListCreateView(BaseResponseMixin, generics.ListCreateAPIView):
    queryset = Announcement.objects.all()
    serializer_class = AnnouncementSerializer
    permission_classes = [permissions.AllowAny]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["event", "priority", "status", "category"]
    search_fields = ["title", "content", "published_by", "category"]
    ordering_fields = ["created_at", "priority", "title"]
    ordering = ["-created_at"]

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        user = self.request.user
        if user and user.is_authenticated:
            ctx["read_announcement_ids"] = set(
                AnnouncementRead.objects.filter(user=user).values_list("announcement_id", flat=True)
            )
        return ctx

    def get_queryset(self):
        queryset = super().get_queryset().order_by("-created_at", "-id")
        user = self.request.user
        event_param = (self.request.query_params.get("event") or "").strip()
        if event_param:
            if event_param.lower() in ("all", "global", "general"):
                queryset = queryset.filter(event__isnull=True)
            else:
                from django.db.models import Q
                return queryset.filter(Q(event_id=event_param) | Q(event__isnull=True), status="Published") if (user.is_authenticated and not user.is_staff) else queryset.filter(event_id=event_param)

        if user.is_authenticated and not user.is_staff:
            from django.db.models import Q
            from apps.tickets.models import Ticket
            joined_event_ids = list(
                Ticket.objects.filter(
                    Q(user=user) | Q(attendee_email__iexact=user.email)
                ).values_list("event_id", flat=True).distinct()
            )
            queryset = queryset.filter(
                Q(event_id__in=joined_event_ids) | Q(event__isnull=True),
                status="Published",
            )
        return queryset

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return self.success_response(data=serializer.data)

    def create(self, request, *args, **kwargs):
        uploaded_file = request.FILES.get("file") or request.FILES.get("attachment")
        if uploaded_file:
            import os
            ext = os.path.splitext(uploaded_file.name)[1].lower()
            if ext in (".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".3gp"):
                return self.error_response(
                    message="Direct video uploads are not allowed. Please paste a YouTube or Vimeo video link instead.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        announcement = serializer.save()

        if uploaded_file:
            import os
            ext = os.path.splitext(uploaded_file.name)[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".heic"):
                ftype = "Image"
            elif ext == ".pdf":
                ftype = "PDF"
            else:
                ftype = "Document"

            size_bytes = getattr(uploaded_file, "size", 0) or 0
            if size_bytes >= 1024 * 1024:
                fsize = f"{size_bytes / (1024 * 1024):.1f} MB"
            else:
                fsize = f"{max(1, size_bytes // 1024)} KB"

            AnnouncementAttachment.objects.create(
                announcement=announcement,
                name=uploaded_file.name,
                file=uploaded_file,
                file_type=ftype,
                size=fsize,
            )

        data = self.get_serializer(announcement).data

        # Broadcast real-time announcement to connected clients
        try:
            from channels.layers import get_channel_layer
            from asgiref.sync import async_to_sync
            cl = get_channel_layer()
            if cl:
                async_to_sync(cl.group_send)("chat_event_group", {
                    "type": "announcement_event",
                    "announcement": data,
                })
        except Exception:
            pass

        # Send FCM push notification to market/event attendees (or all attendees if event=None)
        try:
            from apps.core.utils.push_notifications import send_push_to_users
            from apps.tickets.models import Ticket
            from django.contrib.auth import get_user_model
            if announcement.event_id:
                target_uids = list(
                    Ticket.objects.filter(event_id=announcement.event_id, user__isnull=False)
                    .values_list("user_id", flat=True)
                    .distinct()
                )
            else:
                U = get_user_model()
                target_uids = list(U.objects.filter(is_staff=False, is_active=True).values_list("id", flat=True))
            send_push_to_users(
                target_uids,
                title=announcement.title,
                body=(announcement.content or "")[:140],
                data={"type": "new_announcement", "announcement_id": str(announcement.id)},
            )
        except Exception:
            pass

        return self.created_response(
            data=data,
            message="Announcement created successfully"
        )


class AnnouncementDetailView(BaseResponseMixin, generics.RetrieveUpdateDestroyAPIView):
    queryset = Announcement.objects.all()
    serializer_class = AnnouncementDetailSerializer
    permission_classes = [permissions.AllowAny]

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        return self.success_response(data=serializer.data)

    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return self.updated_response(data=serializer.data, message="Announcement updated successfully")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return self.deleted_response(message="Announcement deleted successfully")


class LatestAnnouncementView(BaseResponseMixin, generics.GenericAPIView):
    """
    Mobile Home Screen / Alert banner: returns the latest published high-priority announcement.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        announcement = Announcement.objects.filter(
            status="Published",
            priority="High Priority"
        ).first()
        if not announcement:
            announcement = Announcement.objects.filter(status="Published").first()

        if not announcement:
            return self.not_found_response(message="No announcement found")

        serializer = AnnouncementDetailSerializer(announcement, context={"request": request})
        return self.success_response(data=serializer.data, message="Latest announcement retrieved")


class MarkAnnouncementReadView(BaseResponseMixin, generics.GenericAPIView):
    """Marks an announcement as read for the authenticated user."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        announcement = Announcement.objects.filter(pk=pk).first()
        if not announcement:
            return self.not_found_response(message="Announcement not found")
        AnnouncementRead.objects.get_or_create(announcement=announcement, user=request.user)
        return self.success_response(
            data={"id": announcement.id, "is_read": True, "is_new": False},
            message="Announcement marked as read",
        )
