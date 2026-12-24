from rest_framework import serializers
from .models import Announcement, AnnouncementAttachment


from apps.events.models import Event


class AnnouncementAttachmentSerializer(serializers.ModelSerializer):
    fileUrl = serializers.SerializerMethodField()

    class Meta:
        model = AnnouncementAttachment
        fields = ["id", "name", "file", "fileUrl", "file_type", "size", "created_at"]

    def get_fileUrl(self, obj):
        if not obj.file:
            return ""
        rel_url = obj.file.url
        request = self.context.get("request")
        if request and rel_url.startswith("/"):
            from django.conf import settings
            host = request.get_host()
            scheme = (
                "https"
                if not settings.DEBUG
                or request.is_secure()
                or request.META.get("HTTP_X_FORWARDED_PROTO") == "https"
                else request.scheme
            )
            return f"{scheme}://{host}{rel_url}" if host else rel_url
        return rel_url


class AnnouncementSerializer(serializers.ModelSerializer):
    event = serializers.PrimaryKeyRelatedField(queryset=Event.objects.all(), required=False, allow_null=True)
    eventName = serializers.SerializerMethodField()
    publishedBy = serializers.CharField(source="published_by", required=False, default="Admin")
    date = serializers.SerializerMethodField()
    attachments = AnnouncementAttachmentSerializer(many=True, read_only=True)
    is_one_way = serializers.SerializerMethodField()
    is_read = serializers.SerializerMethodField()
    is_new = serializers.SerializerMethodField()

    class Meta:
        model = Announcement
        fields = [
            "id",
            "event",
            "eventName",
            "title",
            "category",
            "priority",
            "status",
            "content",
            "video_url",
            "takeaway_time",
            "takeaway_venue",
            "publishedBy",
            "reading_time",
            "is_new",
            "is_read",
            "is_one_way",
            "date",
            "attachments",
            "created_at",
            "updated_at",
        ]

    def get_is_read(self, obj):
        request = self.context.get("request")
        if request and request.user and request.user.is_authenticated:
            read_ids = self.context.get("read_announcement_ids")
            if read_ids is not None:
                return obj.id in read_ids
            return obj.reads.filter(user=request.user).exists()
        return False

    def get_is_new(self, obj):
        return not self.get_is_read(obj)

    def get_eventName(self, obj):
        return obj.event.name if obj.event else "All Events"

    def get_is_one_way(self, obj):
        return True

    def get_date(self, obj):
        if obj.created_at:
            return obj.created_at.strftime("%d %B %Y")
        return ""

    def create(self, validated_data):
        if not validated_data.get("published_by"):
            validated_data["published_by"] = "Admin"
        return super().create(validated_data)


class AnnouncementDetailSerializer(AnnouncementSerializer):
    related_announcements = serializers.SerializerMethodField()

    class Meta(AnnouncementSerializer.Meta):
        fields = AnnouncementSerializer.Meta.fields + ["related_announcements"]

    def get_related_announcements(self, obj):
        related = Announcement.objects.filter(
            event=obj.event,
            status="Published"
        ).exclude(id=obj.id)[:3]
        return AnnouncementSerializer(related, many=True).data
