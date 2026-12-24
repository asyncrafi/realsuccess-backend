import json
import uuid
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync
from django.utils import timezone
from .models import TeamMember, Conversation, ChatMessage, CallLog


def ensure_default_team_members():
    from apps.events.models import Event
    event = Event.objects.filter(status="Active").first() or Event.objects.first()

    member1, _ = TeamMember.objects.get_or_create(
        id=1,
        defaults={
            "name": "RealSuccess Support",
            "display_name": "Event Support Team",
            "email": "support@ourrealsuccess.com",
            "role": "Event Coordinator",
            "online": True,
            "channel_type": "direct-staff",
            "event": event,
            "avatar": "/fallback_avatar.png",
        },
    )
    return member1


def ensure_event_group_for_event(event):
    """Ensures a dedicated WhatsApp-style Event Group TeamMember & shared Conversation exist for an Event."""
    if not event:
        return None, None

    member = TeamMember.objects.filter(channel_type="event-group", event=event).first()
    if not member:
        member = TeamMember.objects.create(
            name=f"{event.name} Group",
            display_name=event.name,
            email=f"event-{event.id}@ourrealsuccess.com",
            role=f"Event Group • {event.venue}",
            online=True,
            channel_type="event-group",
            event=event,
            avatar="/fallback_avatar.png",
        )
    else:
        changed = False
        if member.display_name != event.name:
            member.display_name = event.name
            member.name = f"{event.name} Group"
            changed = True
        expected_role = f"Event Group • {event.venue}"
        if member.role != expected_role:
            member.role = expected_role
            changed = True
        if changed:
            member.save(update_fields=["name", "display_name", "role"])

    conv = Conversation.objects.filter(
        team_member=member,
        channel_type="event-group",
        user__isnull=True,
    ).first()
    if not conv:
        conv = Conversation.objects.create(
            team_member=member,
            channel_type="event-group",
            user=None,
            event=event,
        )
    elif conv.event_id != event.id:
        conv.event = event
        conv.save(update_fields=["event"])

    return member, conv


def ensure_all_event_groups():
    from apps.events.models import Event
    for ev in Event.objects.all():
        ensure_event_group_for_event(ev)


def get_attendee_display_info(user):
    """Returns (display_name, role, avatar) for an attendee user."""
    if not user:
        return "Attendee", "Attendee", "/fallback_avatar.png"

    from apps.tickets.models import Ticket

    ticket = Ticket.objects.filter(user=user).first()
    if not ticket and user.email:
        ticket = Ticket.objects.filter(attendee_email__iexact=user.email).first()

    profile_name = ""
    if hasattr(user, "profile") and user.profile and getattr(user.profile, "name", None):
        cand = str(user.profile.name).strip()
        if cand.lower() not in ("user", "attendee", ""):
            profile_name = cand

    ticket_name = ""
    if ticket and getattr(ticket, "attendee_name", None):
        cand = str(ticket.attendee_name).strip()
        if cand.lower() not in ("user", "attendee", ""):
            ticket_name = cand

    full_name = (user.get_full_name() or "").strip()
    if full_name.lower() in ("user", "attendee"):
        full_name = ""

    email_prefix = user.email.split("@")[0].replace(".", " ").capitalize() if user.email else "Member"

    display_name = (
        profile_name
        or ticket_name
        or full_name
        or email_prefix
    )
    role = user.email or "Attendee"
    avatar = ""
    if hasattr(user, "profile") and user.profile and getattr(user.profile, "profile_picture", None):
        avatar = user.profile.profile_picture.url
    elif ticket and ticket.attendee_avatar:
        avatar = ticket.attendee_avatar.url
    return display_name, role, avatar


def build_ws_payload(conv, msg):
    is_group = conv.channel_type == "event-group"
    if is_group:
        display_name = conv.event.name if conv.event else conv.team_member.display_name
        role = f"Event Group • {conv.event.venue}" if conv.event else "Event Group"
        avatar = (
            conv.event.banner_image.url
            if (conv.event and conv.event.banner_image)
            else "/fallback_avatar.png"
        )
        attendee_email = ""
    else:
        display_name, role, avatar = get_attendee_display_info(conv.user)
        attendee_email = conv.user.email if conv.user else ""

    sender_id = (
        str(msg.sender_staff.id)
        if msg.sender_staff
        else (str(msg.sender_user.id) if msg.sender_user else ("admin" if msg.is_sender else "user"))
    )
    return {
        "type": "chat_message_event",
        "conversation_id": str(conv.id),
        "member_id": str(conv.team_member.id),
        "channel_type": conv.channel_type,
        "sender_user_id": msg.sender_user.id if msg.sender_user else None,
        "attendee_id": f"conv-{conv.id}",
        "attendee_display_name": display_name,
        "attendee_email": attendee_email,
        "attendee_role": role,
        "attendee_avatar": avatar,
        "event_id": conv.event_id,
        "event_name": conv.event.name if conv.event else None,
        "is_staff": bool(msg.is_sender),
        "message": {
            "id": msg.id,
            "senderId": sender_id,
            "senderName": msg.sender_name,
            "text": msg.text,
            "timestamp": msg.timestamp.strftime("%I:%M %p") if msg.timestamp else "",
            "isSender": bool(msg.is_sender),
            "isStaff": bool(msg.is_sender),
            "attachment_url": msg.attachment_url or "",
            "is_read": msg.is_read,
        },
    }


def broadcast_chat_message_sync(conv, msg):
    """Broadcasts a newly saved ChatMessage to admin + target user/group via Redis channel layer."""
    channel_layer = get_channel_layer()
    if not channel_layer:
        return
    payload = build_ws_payload(conv, msg)

    # Always notify admin dashboard group
    async_to_sync(channel_layer.group_send)("chat_admin", payload)

    if conv.channel_type == "event-group":
        async_to_sync(channel_layer.group_send)("chat_event_group", payload)
    elif conv.user:
        async_to_sync(channel_layer.group_send)(f"chat_user_{conv.user.id}", payload)


def save_chat_message_sync(user, raw_member_id, text, attachment_url=""):
    """Resolves conversation, saves ChatMessage, and returns (conv, new_msg)."""
    ensure_default_team_members()
    is_staff = bool(user and user.is_authenticated and user.is_staff)
    auth_user = user if (user and user.is_authenticated) else None

    conv = None
    clean_uuid = str(raw_member_id).strip().replace("conv-", "")
    try:
        uuid_obj = uuid.UUID(clean_uuid)
        conv = Conversation.objects.select_related("user", "team_member", "event").filter(id=uuid_obj).first()
    except ValueError:
        pass

    if not conv and str(raw_member_id).strip().startswith("evt-"):
        try:
            ev_id = int(str(raw_member_id).strip().replace("evt-", ""))
            from apps.events.models import Event
            ev = Event.objects.filter(id=ev_id).first()
            if ev:
                _, conv = ensure_event_group_for_event(ev)
        except (ValueError, TypeError):
            pass

    if not conv:
        staff_member = ensure_default_team_members()
        if is_staff:
            conv = Conversation.objects.filter(
                team_member=staff_member,
                channel_type="direct-staff",
                user__isnull=False,
            ).order_by("-updated_at").first()
            if not conv:
                conv = Conversation.objects.create(
                    team_member=staff_member,
                    channel_type="direct-staff",
                    event=staff_member.event,
                )
        else:
            conv, _ = Conversation.objects.get_or_create(
                team_member=staff_member,
                user=auth_user,
                channel_type="direct-staff",
                defaults={
                    "event": staff_member.event,
                },
            )
    elif conv.channel_type == "event-group" and not is_staff and auth_user:
        # Force 1-on-1 direct-staff conversation even if an older client sends an event-group ID
        staff_member = ensure_default_team_members()
        conv, _ = Conversation.objects.get_or_create(
            team_member=staff_member,
            user=auth_user,
            channel_type="direct-staff",
            defaults={
                "event": conv.event or staff_member.event,
            },
        )

    if is_staff:
        sender_name = "RealSuccess Staff"
    else:
        display_name, _, _ = get_attendee_display_info(auth_user)
        sender_name = display_name

    new_msg = ChatMessage.objects.create(
        conversation=conv,
        sender_user=auth_user,
        sender_staff=conv.team_member if is_staff else None,
        sender_name=sender_name,
        text=text.strip(),
        is_sender=is_staff,
        attachment_url=attachment_url or "",
    )

    conv.updated_at = timezone.now()
    conv.save(update_fields=["updated_at"])

    # Trigger background FCM push notification
    try:
        from apps.core.utils.push_notifications import send_push_to_users
        from django.contrib.auth import get_user_model
        preview = (new_msg.text or ("📎 Attachment" if new_msg.attachment_url else ""))[:120]
        if is_staff and conv.user_id:
            send_push_to_users(
                [conv.user_id],
                title="RealSuccess Staff",
                body=preview,
                data={"type": "new_message", "conversation_id": str(conv.id)},
            )
        elif not is_staff:
            U = get_user_model()
            staff_ids = list(U.objects.filter(is_staff=True, is_active=True).values_list("id", flat=True))
            send_push_to_users(
                staff_ids,
                title=sender_name,
                body=preview,
                data={"type": "new_message", "conversation_id": str(conv.id)},
            )
    except Exception:
        pass

    return conv, new_msg


def delete_chat_message_sync(user, message_id):
    """Deletes a ChatMessage if the user owns it (or is staff). Returns (conv, msg_id, last_msg, last_time, err_code, err_msg)."""
    if not user or not user.is_authenticated:
        return None, None, "", "", "AUTH_REQUIRED", "Authentication required"

    msg = (
        ChatMessage.objects.select_related("conversation", "conversation__event", "conversation__team_member", "conversation__user")
        .filter(id=message_id)
        .first()
    )
    if not msg:
        return None, None, "", "", "NOT_FOUND", "Message not found"

    if user.is_staff:
        if not msg.is_sender:
            return None, None, "", "", "FORBIDDEN", "Admins can only delete admin messages"
    elif not (msg.sender_user_id == user.id and not msg.is_sender):
        return None, None, "", "", "FORBIDDEN", "You can only delete your own messages"

    conv = msg.conversation
    msg_id = msg.id
    msg.delete()

    last_msg = conv.messages.last()
    last_msg_text = ""
    last_msg_time = ""
    if last_msg:
        prefix = f"{last_msg.sender_name}: " if last_msg.sender_name else ""
        body = last_msg.text or ("📎 Attachment" if last_msg.attachment_url else "")
        last_msg_text = f"{prefix}{body}"
        last_msg_time = last_msg.timestamp.strftime("%I:%M %p") if last_msg.timestamp else ""

    return conv, msg_id, last_msg_text, last_msg_time, None, None


def broadcast_message_deleted_sync(conv, message_id, last_message="", last_message_time=""):
    """Broadcasts a message_deleted event to admin + target user/group via Redis channel layer."""
    channel_layer = get_channel_layer()
    if not channel_layer:
        return
    payload = {
        "type": "chat_message_deleted_event",
        "conversation_id": str(conv.id),
        "member_id": str(conv.team_member_id),
        "channel_type": conv.channel_type,
        "attendee_id": f"conv-{conv.id}",
        "event_id": conv.event_id,
        "message_id": message_id,
        "last_message": last_message,
        "last_message_time": last_message_time,
    }

    async_to_sync(channel_layer.group_send)("chat_admin", payload)
    if conv.channel_type == "event-group":
        async_to_sync(channel_layer.group_send)("chat_event_group", payload)
    elif conv.user:
        async_to_sync(channel_layer.group_send)(f"chat_user_{conv.user.id}", payload)


def _resolve_call_conversation(user, target_user_id=None, conversation_id=None):
    conv = None
    if conversation_id:
        try:
            conv_uuid = uuid.UUID(str(conversation_id))
            conv = Conversation.objects.filter(id=conv_uuid).first()
        except (ValueError, TypeError):
            conv = None
    if conv is None:
        uid = target_user_id if (user and user.is_staff) else (user.id if user else None)
        if uid:
            conv = (
                Conversation.objects.filter(user_id=uid, channel_type="direct-staff")
                .order_by("-updated_at")
                .first()
            )
            if conv is None:
                from django.contrib.auth import get_user_model
                target_u = get_user_model().objects.filter(id=uid).first()
                if target_u:
                    staff_member = ensure_default_team_members()
                    conv, _ = Conversation.objects.get_or_create(
                        team_member=staff_member,
                        user=target_u,
                        channel_type="direct-staff",
                        defaults={"event": staff_member.event},
                    )
    return conv


def record_call_event_sync(user, msg_type, target_user_id=None, call_type="audio", conversation_id=None, reason=""):
    """Persists CallLog lifecycle and posts a call-summary bubble into ChatMessage."""
    if not user or not user.is_authenticated:
        return
    if msg_type not in ("call_offer", "call_answer", "call_reject", "call_end"):
        return

    from django.core.cache import cache
    from django.contrib.auth import get_user_model

    conv = _resolve_call_conversation(user, target_user_id=target_user_id, conversation_id=conversation_id)
    cache_key = f"active_call_log_{conv.id}" if conv else f"active_call_log_u_{target_user_id or user.id}"

    if msg_type == "call_offer":
        receiver = None
        if user.is_staff and target_user_id:
            receiver = get_user_model().objects.filter(id=target_user_id).first()
        elif not user.is_staff:
            receiver = get_user_model().objects.filter(is_staff=True, is_active=True).first()
        log = CallLog.objects.create(
            conversation=conv,
            caller=user,
            receiver=receiver,
            initiated_by_staff=bool(user.is_staff),
            call_type=(call_type or "audio").lower()[:16],
            status="ringing",
        )
        cache.set(cache_key, str(log.id), 3600)
        return

    log = None
    log_id = cache.get(cache_key)
    if log_id:
        log = CallLog.objects.filter(id=log_id).first()
    if log is None and conv is not None:
        log = CallLog.objects.filter(conversation=conv, status__in=["ringing", "answered"]).order_by("-started_at").first()
    if log is None:
        return

    if msg_type == "call_answer":
        if log.status == "ringing":
            log.status = "answered"
            log.answered_at = timezone.now()
            log.save(update_fields=["status", "answered_at"])
        return

    # call_reject or call_end
    cache.delete(cache_key)
    if log.status not in ("ringing", "answered"):
        return

    now = timezone.now()
    log.ended_at = now
    if msg_type == "call_reject":
        log.status = "declined"
    elif log.answered_at:
        log.status = "ended"
        log.duration_seconds = max(0, int((now - log.answered_at).total_seconds()))
    else:
        log.status = "missed"
    log.save(update_fields=["status", "ended_at", "duration_seconds"])

    target_conv = log.conversation or conv
    if target_conv:
        call_label = "Video call" if log.call_type == "video" else "Audio call"
        if log.status == "ended":
            mins, secs = divmod(log.duration_seconds, 60)
            summary = f"📞 {call_label} • {mins:02d}:{secs:02d}"
        elif log.status == "declined":
            summary = f"📞 {call_label} • Line busy" if reason == "busy" else f"📞 {call_label} declined"
        else:
            summary = f"📞 Missed {log.call_type} call"

        if log.initiated_by_staff:
            sender_name = "RealSuccess Staff"
        elif log.caller:
            sender_name, _, _ = get_attendee_display_info(log.caller)
        else:
            sender_name = "Attendee"

        msg = ChatMessage.objects.create(
            conversation=target_conv,
            sender_user=log.caller,
            sender_staff=target_conv.team_member if log.initiated_by_staff else None,
            sender_name=sender_name,
            text=summary,
            is_sender=log.initiated_by_staff,
            is_read=False,
        )
        target_conv.save(update_fields=["updated_at"])
        broadcast_chat_message_sync(target_conv, msg)


class ChatConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.user = self.scope.get("user")
        self.groups_joined = []

        if self.user and self.user.is_authenticated:
            if self.user.is_staff:
                await self.channel_layer.group_add("chat_admin", self.channel_name)
                self.groups_joined.append("chat_admin")
            else:
                user_group = f"chat_user_{self.user.id}"
                await self.channel_layer.group_add(user_group, self.channel_name)
                await self.channel_layer.group_add("chat_event_group", self.channel_name)
                self.groups_joined.extend([user_group, "chat_event_group"])
        else:
            await self.channel_layer.group_add("chat_event_group", self.channel_name)
            self.groups_joined.append("chat_event_group")

        await self.accept()
        await self.send(text_data=json.dumps({
            "type": "connection_established",
            "authenticated": bool(self.user and self.user.is_authenticated),
            "is_staff": bool(self.user and self.user.is_authenticated and self.user.is_staff),
            "user_id": self.user.id if (self.user and self.user.is_authenticated) else None,
        }))

        if self.user and self.user.is_authenticated:
            from django.core.cache import cache
            cache_key = "pending_call_admin" if self.user.is_staff else f"pending_call_user_{self.user.id}"
            pending_offer = await database_sync_to_async(cache.get)(cache_key)
            if pending_offer:
                await self.webrtc_signal_event(pending_offer)

    async def disconnect(self, close_code):
        for group_name in self.groups_joined:
            await self.channel_layer.group_discard(group_name, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            await self.send(text_data=json.dumps({"type": "error", "message": "Invalid JSON"}))
            return

        msg_type = data.get("type", "chat_message")
        if msg_type == "ping":
            await self.send(text_data=json.dumps({"type": "pong"}))
            return

        if msg_type in ("chat_message", "send_message"):
            if not self.user or not self.user.is_authenticated:
                await self.send(text_data=json.dumps({
                    "type": "error",
                    "code": "AUTH_REQUIRED",
                    "message": "Session expired. Please log in again to send messages.",
                }))
                return

            text = (data.get("text") or "").strip()
            member_id = (
                data.get("member_id")
                or data.get("conversation_id")
                or (f"evt-{data['event_id']}" if data.get("event_id") else None)
                or "1"
            )
            attachment_url = data.get("attachment_url") or ""

            if not text and not attachment_url:
                await self.send(text_data=json.dumps({"type": "error", "message": "Message text or attachment is required"}))
                return

            conv, new_msg = await database_sync_to_async(save_chat_message_sync)(
                self.user, member_id, text, attachment_url
            )
            payload = await database_sync_to_async(build_ws_payload)(conv, new_msg)

            await self.channel_layer.group_send("chat_admin", payload)
            if conv.channel_type == "event-group":
                await self.channel_layer.group_send("chat_event_group", payload)
            elif conv.user:
                await self.channel_layer.group_send(f"chat_user_{conv.user.id}", payload)

        elif msg_type in ("call_offer", "call_answer", "call_ice_candidate", "call_ringing", "call_reject", "call_end"):
            if not self.user or not self.user.is_authenticated:
                await self.send(text_data=json.dumps({
                    "type": "error",
                    "code": "AUTH_REQUIRED",
                    "message": "Authentication required for calling.",
                }))
                return

            display_name, _, avatar_path = await database_sync_to_async(get_attendee_display_info)(self.user)
            if avatar_path and avatar_path.startswith("/"):
                full_avatar = f"https://api.ourrealsuccess.com{avatar_path}"
            else:
                full_avatar = avatar_path or ""
            call_payload = {
                "type": "webrtc_signal_event",
                "signal_type": msg_type,
                "from_user_id": self.user.id,
                "from_name": "RealSuccess Staff" if self.user.is_staff else display_name,
                "from_avatar": full_avatar,
                "from_is_staff": bool(self.user.is_staff),
                "call_type": data.get("call_type", "audio"),
                "sdp": data.get("sdp"),
                "candidate": data.get("candidate"),
                "conversation_id": data.get("conversation_id"),
                "reason": data.get("reason", ""),
            }
            from django.core.cache import cache
            if msg_type in ("call_offer", "call_answer", "call_reject", "call_end"):
                await database_sync_to_async(record_call_event_sync)(
                    self.user,
                    msg_type,
                    target_user_id=data.get("target_user_id"),
                    call_type=data.get("call_type", "audio"),
                    conversation_id=data.get("conversation_id"),
                    reason=data.get("reason", ""),
                )
            if self.user.is_staff:
                target_uid = data.get("target_user_id")
                if target_uid:
                    target_cache_key = f"pending_call_user_{target_uid}"
                    if msg_type == "call_offer":
                        await database_sync_to_async(cache.set)(target_cache_key, call_payload, 45)
                    elif msg_type in ("call_answer", "call_reject", "call_end"):
                        await database_sync_to_async(cache.delete)(target_cache_key)
                        if data.get("reason") != "busy":
                            await database_sync_to_async(cache.delete)("pending_call_admin")
                    await self.channel_layer.group_send(f"chat_user_{target_uid}", call_payload)
                    if msg_type == "call_offer":
                        from apps.core.utils.push_notifications import send_push_to_users
                        await database_sync_to_async(send_push_to_users)(
                            [int(target_uid)],
                            title="Incoming Call",
                            body="RealSuccess Staff is calling you...",
                            data={
                                "type": "call_offer",
                                "from_user_id": str(self.user.id),
                                "from_name": "RealSuccess Staff",
                                "from_avatar": full_avatar,
                                "call_type": str(data.get("call_type", "audio")),
                                "conversation_id": str(data.get("conversation_id") or ""),
                            },
                        )
                    elif msg_type in ("call_end", "call_reject"):
                        from apps.core.utils.push_notifications import send_push_to_users
                        await database_sync_to_async(send_push_to_users)(
                            [int(target_uid)],
                            title="",
                            body="",
                            data={"type": msg_type, "conversation_id": str(data.get("conversation_id") or "")},
                        )
            else:
                if msg_type == "call_offer":
                    await database_sync_to_async(cache.set)("pending_call_admin", call_payload, 45)
                elif msg_type in ("call_answer", "call_reject", "call_end"):
                    await database_sync_to_async(cache.delete)("pending_call_admin")
                    await database_sync_to_async(cache.delete)(f"pending_call_user_{self.user.id}")
                await self.channel_layer.group_send("chat_admin", call_payload)
                if msg_type == "call_offer":
                    from apps.core.utils.push_notifications import send_push_to_users
                    from django.contrib.auth import get_user_model
                    U = get_user_model()
                    staff_ids = await database_sync_to_async(
                        lambda: list(U.objects.filter(is_staff=True, is_active=True).values_list("id", flat=True))
                    )()
                    await database_sync_to_async(send_push_to_users)(
                        staff_ids,
                        title=f"Incoming Call from {display_name}",
                        body="Tap to answer in RealSuccess",
                        data={"type": "call_offer", "from_user_id": str(self.user.id), "from_name": display_name},
                    )

        elif msg_type == "live_typing":
            # Real-time live draft text visibility: stream what the attendee is
            # currently typing (even before hitting Send) directly to Admin.
            if not self.user or not self.user.is_authenticated or self.user.is_staff:
                return
            display_name, _, _ = await database_sync_to_async(get_attendee_display_info)(self.user)
            await self.channel_layer.group_send("chat_admin", {
                "type": "live_typing_event",
                "user_id": self.user.id,
                "attendee_display_name": display_name,
                "conversation_id": str(data.get("conversation_id") or ""),
                "text": str(data.get("text") or "")[:1000],
            })

        elif msg_type == "delete_message":
            if not self.user or not self.user.is_authenticated:
                await self.send(text_data=json.dumps({
                    "type": "error",
                    "code": "AUTH_REQUIRED",
                    "message": "Session expired. Please log in again to delete messages.",
                }))
                return

            raw_msg_id = data.get("message_id")
            try:
                message_id = int(raw_msg_id)
            except (TypeError, ValueError):
                await self.send(text_data=json.dumps({"type": "error", "message": "Valid message_id is required"}))
                return

            conv, msg_id, last_msg_text, last_msg_time, err_code, err_msg = await database_sync_to_async(
                delete_chat_message_sync
            )(self.user, message_id)

            if err_code:
                await self.send(text_data=json.dumps({
                    "type": "error",
                    "code": err_code,
                    "message": err_msg,
                }))
                return

            payload = {
                "type": "chat_message_deleted_event",
                "conversation_id": str(conv.id),
                "member_id": str(conv.team_member_id),
                "channel_type": conv.channel_type,
                "attendee_id": f"conv-{conv.id}",
                "event_id": conv.event_id,
                "message_id": msg_id,
                "last_message": last_msg_text,
                "last_message_time": last_msg_time,
            }
            await self.channel_layer.group_send("chat_admin", payload)
            if conv.channel_type == "event-group":
                await self.channel_layer.group_send("chat_event_group", payload)
            elif conv.user:
                await self.channel_layer.group_send(f"chat_user_{conv.user.id}", payload)

        elif msg_type in ("call_offer", "call_answer", "call_ice_candidate", "call_ringing", "call_reject", "call_end"):
            if not self.user or not self.user.is_authenticated:
                await self.send(text_data=json.dumps({
                    "type": "error",
                    "code": "AUTH_REQUIRED",
                    "message": "Authentication required for calling.",
                }))
                return

            display_name, _, avatar_path = await database_sync_to_async(get_attendee_display_info)(self.user)
            if avatar_path and avatar_path.startswith("/"):
                full_avatar = f"https://api.ourrealsuccess.com{avatar_path}"
            else:
                full_avatar = avatar_path or ""
            call_payload = {
                "type": "webrtc_signal_event",
                "signal_type": msg_type,
                "from_user_id": self.user.id,
                "from_name": "RealSuccess Staff" if self.user.is_staff else display_name,
                "from_avatar": full_avatar,
                "from_is_staff": bool(self.user.is_staff),
                "call_type": data.get("call_type", "audio"),
                "sdp": data.get("sdp"),
                "candidate": data.get("candidate"),
                "conversation_id": data.get("conversation_id"),
                "reason": data.get("reason", ""),
            }
            from django.core.cache import cache
            if msg_type in ("call_offer", "call_answer", "call_reject", "call_end"):
                await database_sync_to_async(record_call_event_sync)(
                    self.user,
                    msg_type,
                    target_user_id=data.get("target_user_id"),
                    call_type=data.get("call_type", "audio"),
                    conversation_id=data.get("conversation_id"),
                    reason=data.get("reason", ""),
                )
            if self.user.is_staff:
                target_uid = data.get("target_user_id")
                if target_uid:
                    target_cache_key = f"pending_call_user_{target_uid}"
                    if msg_type == "call_offer":
                        await database_sync_to_async(cache.set)(target_cache_key, call_payload, 45)
                    elif msg_type in ("call_answer", "call_reject", "call_end"):
                        await database_sync_to_async(cache.delete)(target_cache_key)
                        if data.get("reason") != "busy":
                            await database_sync_to_async(cache.delete)("pending_call_admin")
                    await self.channel_layer.group_send(f"chat_user_{target_uid}", call_payload)
                    if msg_type == "call_offer":
                        from apps.core.utils.push_notifications import send_push_to_users
                        await database_sync_to_async(send_push_to_users)(
                            [int(target_uid)],
                            title="Incoming Call",
                            body="RealSuccess Staff is calling you...",
                            data={
                                "type": "call_offer",
                                "from_user_id": str(self.user.id),
                                "from_name": "RealSuccess Staff",
                                "from_avatar": full_avatar,
                                "call_type": str(data.get("call_type", "audio")),
                                "conversation_id": str(data.get("conversation_id") or ""),
                            },
                        )
                    elif msg_type in ("call_end", "call_reject"):
                        from apps.core.utils.push_notifications import send_push_to_users
                        await database_sync_to_async(send_push_to_users)(
                            [int(target_uid)],
                            title="",
                            body="",
                            data={"type": msg_type, "conversation_id": str(data.get("conversation_id") or "")},
                        )
            else:
                if msg_type == "call_offer":
                    await database_sync_to_async(cache.set)("pending_call_admin", call_payload, 45)
                elif msg_type in ("call_answer", "call_reject", "call_end"):
                    await database_sync_to_async(cache.delete)("pending_call_admin")
                    await database_sync_to_async(cache.delete)(f"pending_call_user_{self.user.id}")
                await self.channel_layer.group_send("chat_admin", call_payload)
                if msg_type == "call_offer":
                    from apps.core.utils.push_notifications import send_push_to_users
                    from django.contrib.auth import get_user_model
                    U = get_user_model()
                    staff_ids = await database_sync_to_async(
                        lambda: list(U.objects.filter(is_staff=True, is_active=True).values_list("id", flat=True))
                    )()
                    await database_sync_to_async(send_push_to_users)(
                        staff_ids,
                        title=f"Incoming Call from {display_name}",
                        body="Tap to answer in RealSuccess",
                        data={"type": "call_offer", "from_user_id": str(self.user.id), "from_name": display_name},
                    )

    async def chat_message_event(self, event):
        """Forwards broadcast message to WebSocket client with per-recipient isSender flag."""
        msg_data = dict(event["message"])
        is_staff_msg = event.get("is_staff", False)
        sender_user_id = event.get("sender_user_id")

        if self.user and self.user.is_authenticated and self.user.is_staff:
            msg_data["isSender"] = bool(is_staff_msg)
        elif self.user and self.user.is_authenticated:
            msg_data["isSender"] = bool(not is_staff_msg and sender_user_id == self.user.id)
        else:
            msg_data["isSender"] = bool(is_staff_msg)

        out = {
            "type": "new_message",
            "conversation_id": event["conversation_id"],
            "member_id": event["member_id"],
            "channel_type": event["channel_type"],
            "attendee_id": event["attendee_id"],
            "attendee_display_name": event["attendee_display_name"],
            "attendee_email": event["attendee_email"],
            "attendee_role": event["attendee_role"],
            "attendee_avatar": event["attendee_avatar"],
            "event_id": event.get("event_id"),
            "event_name": event["event_name"],
            "message": msg_data,
        }
        await self.send(text_data=json.dumps(out))

    async def chat_message_deleted_event(self, event):
        """Notifies WebSocket clients when a message has been deleted/unsent."""
        await self.send(text_data=json.dumps({
            "type": "message_deleted",
            "conversation_id": event["conversation_id"],
            "member_id": event["member_id"],
            "channel_type": event["channel_type"],
            "attendee_id": event["attendee_id"],
            "event_id": event.get("event_id"),
            "message_id": event["message_id"],
            "last_message": event.get("last_message", ""),
            "last_message_time": event.get("last_message_time", ""),
        }))

    async def live_typing_event(self, event):
        """Forwards real-time attendee draft text to connected admin clients."""
        await self.send(text_data=json.dumps({
            "type": "live_typing",
            "user_id": event["user_id"],
            "attendee_display_name": event.get("attendee_display_name", ""),
            "conversation_id": event.get("conversation_id", ""),
            "text": event.get("text", ""),
        }))

    async def announcement_event(self, event):
        """Forwards real-time market announcement to connected clients."""
        await self.send(text_data=json.dumps({
            "type": "new_announcement",
            "announcement": event["announcement"],
        }))

    async def webrtc_signal_event(self, event):
        """Relays P2P WebRTC call signaling between Admin and Attendee."""
        await self.send(text_data=json.dumps({
            "type": event["signal_type"],
            "from_user_id": event["from_user_id"],
            "from_name": event["from_name"],
            "from_avatar": event.get("from_avatar", ""),
            "from_is_staff": event["from_is_staff"],
            "call_type": event.get("call_type", "audio"),
            "sdp": event.get("sdp"),
            "candidate": event.get("candidate"),
            "conversation_id": event.get("conversation_id"),
            "reason": event.get("reason", ""),
        }))
