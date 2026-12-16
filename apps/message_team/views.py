import os
import uuid
from rest_framework import status
from rest_framework.views import APIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.parsers import MultiPartParser, FormParser
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
from django.conf import settings
from django.shortcuts import get_object_or_404
from django.db.models import Q
from apps.core.utils.mixins import BaseResponseMixin
from .models import TeamMember, Conversation
from .serializers import TeamMemberSerializer, ChatMessageSerializer, SendMessageRequestSerializer
from .consumers import (
    ensure_default_team_members,
    ensure_all_event_groups,
    get_attendee_display_info,
    save_chat_message_sync,
    broadcast_chat_message_sync,
    delete_chat_message_sync,
    broadcast_message_deleted_sync,
)


class TeamMemberListMessagesView(BaseResponseMixin, APIView):
    """
    Get list of event groups & direct conversations with messages.
    Supports both dashboard (?mode=admin or staff JWT) and mobile client.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        staff_member = ensure_default_team_members()
        user = request.user if request.user.is_authenticated else None
        is_admin_mode = (
            (user and user.is_staff)
            or request.query_params.get("mode") == "admin"
        )

        if is_admin_mode:
            from django.contrib.auth import get_user_model
            from apps.tickets.models import Ticket

            User = get_user_model()
            ticket_user_ids = list(
                Ticket.objects.filter(user__isnull=False)
                .values_list("user_id", flat=True)
                .distinct()
            )
            for uid in ticket_user_ids:
                att_user = User.objects.filter(id=uid, is_staff=False).first()
                if att_user:
                    Conversation.objects.get_or_create(
                        team_member=staff_member,
                        user=att_user,
                        channel_type="direct-staff",
                        defaults={"event": staff_member.event},
                    )

            direct_convs = (
                Conversation.objects.filter(
                    channel_type="direct-staff",
                    user__isnull=False,
                )
                .exclude(user__is_staff=True)
                .select_related("user", "user__profile", "team_member", "event")
                .prefetch_related("messages")
                .order_by("-updated_at")
            )

            result = []
            for conv in direct_convs:
                display_name, role, avatar = get_attendee_display_info(conv.user)
                if avatar and avatar.startswith("/media/"):
                    host = request.get_host()
                    scheme = "https" if not settings.DEBUG or request.is_secure() or request.META.get("HTTP_X_FORWARDED_PROTO") == "https" else request.scheme
                    avatar = f"{scheme}://{host}{avatar}" if host else avatar

                last_msg = conv.messages.last()
                last_msg_text = ""
                if last_msg:
                    body = last_msg.text or ("📎 Attachment" if last_msg.attachment_url else "")
                    last_msg_text = f"Staff: {body}" if last_msg.is_sender else body

                result.append({
                    "id": f"conv-{conv.id}",
                    "conversationId": str(conv.id),
                    "memberId": str(conv.team_member.id),
                    "userId": conv.user_id,
                    "name": conv.user.email or display_name,
                    "displayName": display_name,
                    "email": conv.user.email or "",
                    "avatar": avatar,
                    "role": role,
                    "online": True,
                    "channelType": "direct-staff",
                    "eventId": conv.event_id,
                    "eventName": conv.event.name if conv.event else None,
                    "lastMessage": last_msg_text,
                    "lastMessageTime": last_msg.timestamp.strftime("%I:%M %p") if (last_msg and last_msg.timestamp) else "",
                    "unreadCount": conv.messages.filter(is_read=False, is_sender=False).count(),
                    "messages": ChatMessageSerializer(conv.messages.all(), many=True, context={"request": request}).data,
                })

            return self.success_response(data=result, message="Direct attendee conversations retrieved successfully")

        # For Mobile Attendee Client: 1-on-1 Direct Staff Support only (no group chats)
        members = TeamMember.objects.filter(channel_type="direct-staff").select_related("event").prefetch_related("conversations__messages")
        serializer = TeamMemberSerializer(members, many=True, context={"request": request})
        return self.success_response(
            data=serializer.data,
            message="Direct support channel retrieved successfully",
        )


class EventGroupListView(BaseResponseMixin, APIView):
    """
    Deprecated: Group chat has been replaced by 1-on-1 direct chat between Admin and Attendee.
    Returns an empty list for backwards compatibility.
    """
    permission_classes = [AllowAny]

    def get(self, request):
        return self.success_response(
            data=[],
            message="Group chats are disabled; use 1-on-1 direct chat.",
        )


class SendChatMessageView(BaseResponseMixin, APIView):
    """
    Send a message to a team member, attendee conversation, or channel.
    Requires authenticated user (admin or attendee) so sender identity is never anonymous.
    Also broadcasts over WebSockets so both Admin Dashboard & Flutter update in real time.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = SendMessageRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return self.error_response(
                message="Invalid payload",
                errors=serializer.errors,
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        raw_member_id = str(serializer.validated_data["member_id"]).strip()
        text = (serializer.validated_data.get("text") or "").strip()
        attachment_url = (serializer.validated_data.get("attachment_url") or "").strip()

        user = request.user if request.user.is_authenticated else None
        conv, new_msg = save_chat_message_sync(user, raw_member_id, text, attachment_url)

        # Broadcast real-time WebSocket event
        try:
            broadcast_chat_message_sync(conv, new_msg)
        except Exception as e:
            print(f"⚠️ [WS Broadcast Warning] {e}", flush=True)

        return self.success_response(
            data=ChatMessageSerializer(new_msg, context={"request": request}).data,
            message="Message sent successfully",
            status_code=status.HTTP_201_CREATED,
        )


class ChatAttachmentUploadView(BaseResponseMixin, APIView):
    """
    Uploads a chat attachment (image, PDF, doc, etc.) and returns its public URL.
    """
    permission_classes = [AllowAny]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        uploaded_file = request.FILES.get("file") or request.FILES.get("attachment")
        if not uploaded_file:
            return self.error_response(
                message="No file provided. Send multipart form-data with key 'file'.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        ext = os.path.splitext(uploaded_file.name)[1]
        safe_name = f"chat_attachments/{uuid.uuid4().hex}{ext}"
        saved_path = default_storage.save(safe_name, ContentFile(uploaded_file.read()))
        relative_url = f"{settings.MEDIA_URL}{saved_path}"

        # Build absolute HTTPS URL
        scheme = "https" if not settings.DEBUG or request.is_secure() or request.META.get("HTTP_X_FORWARDED_PROTO") == "https" else request.scheme
        host = request.get_host()
        full_url = f"{scheme}://{host}{relative_url}" if host else relative_url

        return self.success_response(
            data={
                "url": full_url,
                "relative_url": relative_url,
                "filename": uploaded_file.name,
                "size": uploaded_file.size,
                "content_type": uploaded_file.content_type,
            },
            message="Attachment uploaded successfully",
            status_code=status.HTTP_201_CREATED,
        )


class ConversationMessagesView(BaseResponseMixin, APIView):
    """
    Retrieve message history for a specific conversation.
    """
    permission_classes = [AllowAny]

    def get(self, request, pk):
        conv = get_object_or_404(Conversation, pk=pk)
        messages = conv.messages.all()
        serializer = ChatMessageSerializer(messages, many=True, context={"request": request})
        return self.success_response(
            data=serializer.data,
            message="Messages retrieved successfully",
        )


class MarkConversationReadView(BaseResponseMixin, APIView):
    """
    Marks all unread user messages in a conversation as read (used when Admin opens a chat).
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        conv = get_object_or_404(Conversation, pk=pk)
        if request.user.is_staff:
            conv.messages.filter(is_read=False, is_sender=False).update(is_read=True)
        else:
            conv.messages.filter(is_read=False, is_sender=True).update(is_read=True)
        return self.success_response(
            data={"conversation_id": str(conv.id), "unreadCount": 0},
            message="Conversation marked as read",
        )


class DeleteChatMessageView(BaseResponseMixin, APIView):
    """
    Delete (unsend) a chat message.
    Users can delete their own messages; staff can delete any message.
    Broadcasts `message_deleted` over WebSockets to all connected clients.
    """
    permission_classes = [IsAuthenticated]

    def delete(self, request, pk):
        conv, msg_id, last_msg_text, last_msg_time, err_code, err_msg = delete_chat_message_sync(
            request.user, pk
        )
        if err_code == "NOT_FOUND":
            return self.error_response(message=err_msg, status_code=status.HTTP_404_NOT_FOUND)
        if err_code == "FORBIDDEN":
            return self.error_response(message=err_msg, status_code=status.HTTP_403_FORBIDDEN)
        if err_code:
            return self.error_response(message=err_msg, status_code=status.HTTP_400_BAD_REQUEST)

        try:
            broadcast_message_deleted_sync(conv, msg_id, last_msg_text, last_msg_time)
        except Exception as e:
            print(f"⚠️ [WS Delete Broadcast Warning] {e}", flush=True)

        return self.success_response(
            data={"message_id": msg_id, "conversation_id": str(conv.id)},
            message="Message deleted successfully",
        )
