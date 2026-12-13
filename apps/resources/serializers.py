from rest_framework import serializers
from .models import Resource, UserResourceDownload


from apps.events.models import Event


class ResourceSerializer(serializers.ModelSerializer):
    event = serializers.PrimaryKeyRelatedField(queryset=Event.objects.all(), required=False, allow_null=True)
    eventName = serializers.CharField(source="event.name", read_only=True)
    fileSize = serializers.CharField(source="file_size", required=False, default="2.4 MB")
    fileUrl = serializers.SerializerMethodField()
    date = serializers.SerializerMethodField()

    class Meta:
        model = Resource
        fields = [
            "id",
            "event",
            "eventName",
            "title",
            "description",
            "category",
            "type",
            "status",
            "file",
            "fileSize",
            "fileUrl",
            "is_featured",
            "download_count",
            "date",
            "created_at",
            "updated_at",
        ]

    def get_fileUrl(self, obj):
        rel_url = obj.file.url if obj.file else obj.file_url
        if not rel_url:
            return ""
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

    def get_date(self, obj):
        if obj.created_at:
            return obj.created_at.strftime("%d %B %Y")
        return ""

    def create(self, validated_data):
        if not validated_data.get("event"):
            ev = Event.objects.first()
            if not ev:
                ev = Event.objects.create(name="RealSuccess Main Event", access_code="RS-MAIN-001")
            validated_data["event"] = ev

        uploaded_file = validated_data.get("file")
        if uploaded_file:
            import os
            ext = os.path.splitext(uploaded_file.name)[1].lower()
            if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".heic"):
                validated_data["type"] = "Image"
            elif ext in (".mp4", ".mov", ".avi", ".mkv", ".webm"):
                validated_data["type"] = "Video"
            elif ext == ".pdf":
                validated_data["type"] = "PDF"
            else:
                validated_data["type"] = "Document"

            size_bytes = getattr(uploaded_file, "size", 0) or 0
            if size_bytes >= 1024 * 1024:
                validated_data["file_size"] = f"{size_bytes / (1024 * 1024):.1f} MB"
            elif size_bytes > 0:
                validated_data["file_size"] = f"{max(1, size_bytes // 1024)} KB"

        if not validated_data.get("file_size"):
            validated_data["file_size"] = "2.4 MB"
        return super().create(validated_data)


class UserResourceDownloadSerializer(serializers.ModelSerializer):
    resource = ResourceSerializer(read_only=True)

    class Meta:
        model = UserResourceDownload
        fields = ["id", "resource", "downloaded_at"]
