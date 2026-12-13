from rest_framework import serializers
from .models import TeamMember, Conversation, ChatMessage


class ChatMessageSerializer(serializers.ModelSerializer):
    senderId = serializers.SerializerMethodField()
    senderName = serializers.SerializerMethodField()
    isSender = serializers.SerializerMethodField()
    timestamp = serializers.SerializerMethodField()

    class Meta:
        model = ChatMessage
        fields = [
            "id",
            "senderId",
            "senderName",
            "text",
            "timestamp",
            "isSender",
            "attachment_url",
            "is_read",
        ]

    def get_senderId(self, obj):
        if obj.sender_staff:
            return str(obj.sender_staff.id)
        if obj.sender_user:
            return str(obj.sender_user.id)
        return "admin" if obj.is_sender else "user"

    def get_senderName(self, obj):
        if obj.is_sender:
            return obj.sender_name or "RealSuccess Staff"
        if obj.sender_name and obj.sender_name.strip().lower() not in ("attendee", "user", ""):
            return obj.sender_name
        target_user = obj.sender_user or (obj.conversation.user if obj.conversation else None)
        if target_user:
            from .consumers import get_attendee_display_info
            display_name, _, _ = get_attendee_display_info(target_user)
            return display_name
        return obj.sender_name or "Member"

    def get_isSender(self, obj):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            if request.user.is_staff:
                return bool(obj.is_sender or obj.sender_user == request.user)
            else:
                return bool(obj.sender_user == request.user and not obj.is_sender)
        return bool(obj.is_sender)

    def get_timestamp(self, obj):
        return obj.timestamp.strftime("%I:%M %p") if obj.timestamp else ""


class TeamMemberSerializer(serializers.ModelSerializer):
    displayName = serializers.CharField(source="display_name")
    channelType = serializers.CharField(source="channel_type")
    conversationId = serializers.SerializerMethodField()
    eventId = serializers.SerializerMethodField()
    memberCount = serializers.SerializerMethodField()
    avatar = serializers.SerializerMethodField()
    eventName = serializers.SerializerMethodField()
    lastMessage = serializers.SerializerMethodField()
    lastMessageTime = serializers.SerializerMethodField()
    unreadCount = serializers.SerializerMethodField()
    messages = serializers.SerializerMethodField()

    class Meta:
        model = TeamMember
        fields = [
            "id",
            "conversationId",
            "name",
            "displayName",
            "email",
            "avatar",
            "role",
            "online",
            "channelType",
            "eventId",
            "eventName",
            "memberCount",
            "lastMessage",
            "lastMessageTime",
            "unreadCount",
            "messages",
        ]

    def get_avatar(self, obj):
        if obj.channel_type == "event-group" and obj.event and obj.event.banner_image:
            rel_url = obj.event.banner_image.url
            request = self.context.get("request")
            if request and rel_url.startswith("/"):
                from django.conf import settings
                host = request.get_host()
                scheme = "https" if not settings.DEBUG or request.is_secure() or request.META.get("HTTP_X_FORWARDED_PROTO") == "https" else request.scheme
                return f"{scheme}://{host}{rel_url}" if host else rel_url
            return rel_url
        return obj.avatar or "/fallback_avatar.png"

    def get_eventId(self, obj):
        return obj.event_id

    def get_eventName(self, obj):
        return obj.event.name if obj.event else None

    def get_memberCount(self, obj):
        if obj.channel_type == "event-group" and obj.event:
            return obj.event.tickets.count()
        return 1

    def get_conversationId(self, obj):
        conv = self._get_conversation(obj)
        return str(conv.id) if conv else None

    def _get_conversation(self, obj):
        request = self.context.get("request")
        user = request.user if request and request.user.is_authenticated else None
        if obj.channel_type == "event-group":
            return (
                obj.conversations.filter(channel_type="event-group", user__isnull=True).first()
                or obj.conversations.first()
            )
        if user and not user.is_staff:
            return obj.conversations.filter(user=user).first()
        return obj.conversations.first()

    def get_lastMessage(self, obj):
        conv = self._get_conversation(obj)
        if conv:
            last_msg = conv.messages.last()
            return last_msg.text if last_msg else ""
        return ""

    def get_lastMessageTime(self, obj):
        conv = self._get_conversation(obj)
        if conv:
            last_msg = conv.messages.last()
            return last_msg.timestamp.strftime("%I:%M %p") if (last_msg and last_msg.timestamp) else ""
        return ""

    def get_unreadCount(self, obj):
        conv = self._get_conversation(obj)
        if conv:
            return conv.messages.filter(is_read=False).count()
        return 0

    def get_messages(self, obj):
        conv = self._get_conversation(obj)
        if conv:
            return ChatMessageSerializer(conv.messages.all(), many=True, context=self.context).data
        return []


class SendMessageRequestSerializer(serializers.Serializer):
    member_id = serializers.CharField(required=True)
    text = serializers.CharField(required=False, allow_blank=True, default="")
    attachment_url = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if not (attrs.get("text") or "").strip() and not (attrs.get("attachment_url") or "").strip():
            raise serializers.ValidationError("Either text or attachment_url is required.")
        return attrs
