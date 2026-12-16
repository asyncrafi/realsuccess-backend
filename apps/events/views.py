from rest_framework import generics, status, permissions, filters
from django_filters.rest_framework import DjangoFilterBackend
from django.utils import timezone
from django.db import transaction
from django.contrib.auth import get_user_model
from apps.core.utils.mixins import BaseResponseMixin
from .models import Event, EventStory
from .serializers import (
    EventSerializer,
    EventDetailSerializer,
    EventStorySerializer,
    VerifyAccessCodeSerializer,
    EventQRRegisterSerializer,
    EventAssignMembersSerializer,
)


class EventListCreateView(BaseResponseMixin, generics.ListCreateAPIView):
    queryset = Event.objects.all()
    serializer_class = EventSerializer
    permission_classes = [permissions.AllowAny]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["status", "venue"]
    search_fields = ["name", "venue", "access_code", "description"]
    ordering_fields = ["created_at", "start_date", "name"]
    ordering = ["-created_at", "-id"]

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return self.success_response(data=serializer.data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        event = serializer.save()
        try:
            from apps.message_team.consumers import ensure_event_group_for_event
            ensure_event_group_for_event(event)
        except Exception as e:
            print(f"⚠️ [EventGroup Create Warning] {e}", flush=True)
        return self.created_response(
            data=self.get_serializer(event).data,
            message="Event created successfully"
        )


class EventDetailView(BaseResponseMixin, generics.RetrieveUpdateDestroyAPIView):
    queryset = Event.objects.all()
    serializer_class = EventDetailSerializer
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
        return self.updated_response(data=serializer.data, message="Event updated successfully")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        instance.delete()
        return self.deleted_response(message="Event deleted successfully")


class CurrentEventView(BaseResponseMixin, generics.GenericAPIView):
    """
    Mobile Home Screen Endpoint:
    Returns the currently active / nearest upcoming event with live countdown details.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        now = timezone.now().date()
        # Active event first, or nearest upcoming
        event = Event.objects.filter(status="Active").first()
        if not event:
            event = Event.objects.filter(start_date__gte=now).order_by("start_date").first()
        if not event:
            event = Event.objects.first()

        if not event:
            return self.not_found_response(message="No event found")

        serializer = EventDetailSerializer(event)
        data = serializer.data

        # Calculate countdown components
        event_datetime = event.start_datetime
        time_diff = event_datetime - timezone.now()
        total_seconds = max(0, int(time_diff.total_seconds()))

        days = total_seconds // 86400
        hours = (total_seconds % 86400) // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60

        data["countdown"] = {
            "days": f"{days:02d}",
            "hours": f"{hours:02d}",
            "minutes": f"{minutes:02d}",
            "seconds": f"{seconds:02d}",
            "total_seconds": total_seconds,
            "is_live": total_seconds == 0,
        }

        return self.success_response(data=data, message="Current event retrieved successfully")


class VerifyAccessCodeView(BaseResponseMixin, generics.GenericAPIView):
    """
    Mobile Event Access Screen Endpoint:
    Validates the event access code entered by the user (e.g. RS-AUG-2026-001).
    """
    serializer_class = VerifyAccessCodeSerializer
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        code = serializer.validated_data["access_code"].strip()

        try:
            event = Event.objects.get(access_code__iexact=code)

            # Cache the verified event for the client's IP so subsequent auth calls resolve the event
            from apps.accounts.utils.event_auth_helpers import get_client_ip
            from django.core.cache import cache
            client_ip = get_client_ip(request)
            if client_ip:
                cache.set(f"last_event_code_{client_ip}", event.access_code, timeout=3600)
                cache.set(f"last_event_id_{client_ip}", event.id, timeout=3600)

            return self.success_response(
                data={
                    "event_id": event.id,
                    "event_name": event.name,
                    "venue": event.venue,
                    "status": event.status,
                    "price": str(event.price),
                    "is_free": event.is_free,
                    "price_display": "Free" if event.is_free else f"${event.price:,.2f}",
                    "qr_registration_token": event.qr_registration_token,
                    "start_date": event.start_date.isoformat(),
                    "end_date": event.end_date.isoformat(),
                    "start_time": event.start_time.strftime("%H:%M:%S") if event.start_time else "09:00:00",
                    "end_time": event.end_time.strftime("%H:%M:%S") if event.end_time else "17:00:00",
                    "check_in_early_minutes": event.check_in_early_minutes,
                    "check_in_time": event.check_in_time.strftime("%H:%M:%S"),
                    "check_in_time_display": event.check_in_time.strftime("%I:%M %p").lstrip("0"),
                    "is_check_in_open": event.is_check_in_open,
                },
                message="Access code verified successfully"
            )
        except Event.DoesNotExist:
            return self.error_response(
                message="Invalid event access code. Please check your code and try again.",
                error_code="INVALID_ACCESS_CODE",
                status_code=status.HTTP_404_NOT_FOUND
            )


class EventStoryListCreateView(BaseResponseMixin, generics.ListCreateAPIView):
    serializer_class = EventStorySerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        event_id = self.kwargs.get("event_id")
        return EventStory.objects.filter(event_id=event_id)

    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)
        return self.success_response(data=serializer.data)

    def create(self, request, *args, **kwargs):
        event_id = self.kwargs.get("event_id")
        event = Event.objects.get(pk=event_id)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        story = serializer.save(event=event)
        return self.created_response(data=self.get_serializer(story).data)


class EventByQRTokenView(BaseResponseMixin, generics.GenericAPIView):
    """
    Mobile Event QR Scan Endpoint:
    Resolves an Event from its unique qr_registration_token (EVT-...) or access_code
    and returns full event details including price.
    Rejects Ticket QR codes (TKT-...) to enforce separation between Event QR and Ticket QR.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, token):
        clean_token = (token or "").strip()
        if clean_token.upper().startswith("TKT-") or clean_token.upper().startswith("REALSUCCESS_TICKET:"):
            return self.error_response(
                message="This is an individual entry ticket QR code, not an event registration QR code.",
                error_code="INVALID_EVENT_QR",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        # Support full URL or raw token
        if "/" in clean_token:
            clean_token = clean_token.rstrip("/").split("/")[-1]

        event = (
            Event.objects.filter(qr_registration_token__iexact=clean_token).first()
            or Event.objects.filter(access_code__iexact=clean_token).first()
        )
        if not event:
            return self.error_response(
                message="Event not found for this QR code.",
                error_code="EVENT_NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        serializer = EventDetailSerializer(event)
        return self.success_response(data=serializer.data, message="Event details retrieved successfully")


class EventQRRegisterView(BaseResponseMixin, generics.GenericAPIView):
    """
    Event Registration Endpoint (via Event QR scan or event_id):
    Creates a unique individual Ticket for the user & event.
    - Free events -> payment_status='Paid', registration_status='Confirmed'
    - Paid events -> payment_status='Pending Payment', registration_status='Pending'
    Prevents duplicate registrations for the same user/email and event.
    """
    serializer_class = EventQRRegisterSerializer
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        token = (data.get("qr_registration_token") or "").strip()
        if token.upper().startswith("TKT-") or token.upper().startswith("REALSUCCESS_TICKET:"):
            return self.error_response(
                message="Cannot register using a ticket entry QR code. Please scan the event QR code.",
                error_code="INVALID_EVENT_QR",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if "/" in token:
            token = token.rstrip("/").split("/")[-1]

        event = None
        if token:
            event = (
                Event.objects.filter(qr_registration_token__iexact=token).first()
                or Event.objects.filter(access_code__iexact=token).first()
            )
        elif data.get("event_id"):
            event = Event.objects.filter(id=data["event_id"]).first()
        elif data.get("access_code"):
            event = Event.objects.filter(access_code__iexact=data["access_code"].strip()).first()

        if not event:
            return self.error_response(
                message="Event not found. Please scan a valid event QR code.",
                error_code="EVENT_NOT_FOUND",
                status_code=status.HTTP_404_NOT_FOUND,
            )

        User = get_user_model()
        auth_user = request.user if request.user.is_authenticated else None
        email = (data.get("email") or (auth_user.email if auth_user else "")).strip().lower()

        if not email:
            return self.error_response(
                message="Email is required to register for this event.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if not auth_user:
            auth_user = User.objects.filter(email__iexact=email).first()

        # Direct email join (no OTP): create/activate user immediately
        if not auth_user:
            import uuid as _uuid
            auth_user = User.objects.create(email=email, is_active=True)
            auth_user.set_password(f"Pass-{_uuid.uuid4().hex[:12]}!")
            auth_user.save()
        elif not auth_user.is_active:
            auth_user.is_active = True
            auth_user.save(update_fields=["is_active"])

        from apps.accounts.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=auth_user)

        profile_name = getattr(profile, "name", "") or ""
        attendee_name = (data.get("name") or profile_name or email.split("@")[0].replace(".", " ").capitalize()).strip()
        attendee_phone = (data.get("phone") or "").strip()
        ticket_type = data.get("ticket_type") or "General"

        from apps.tickets.models import Ticket
        from apps.tickets.serializers import MyTicketDetailSerializer
        from apps.message_team.consumers import ensure_event_group_for_event
        from apps.accounts.utils.send_otp_email import send_event_confirmation_email_async
        from rest_framework_simplejwt.tokens import RefreshToken

        with transaction.atomic():
            existing = Ticket.objects.filter(event=event, attendee_email__iexact=email).first()
            if not existing and auth_user:
                existing = Ticket.objects.filter(event=event, user=auth_user).first()

            if existing:
                if not existing.user and auth_user:
                    existing.user = auth_user
                    existing.save(update_fields=["user"])
                ticket = existing
                already_registered = True
            else:
                payment_status = "Paid" if event.is_free else "Pending Payment"
                ticket = Ticket.objects.create(
                    event=event,
                    user=auth_user,
                    attendee_name=attendee_name,
                    attendee_email=email,
                    attendee_phone=attendee_phone,
                    ticket_type=ticket_type,
                    payment_status=payment_status,
                    registration_status="Confirmed",
                    ticket_status="Unused",
                    access_code=event.access_code,
                    price_amount=event.price,
                )
                already_registered = False

        # Automatically add user's event to Event Group chat
        member, conv = ensure_event_group_for_event(event)
        event_group_data = {
            "id": str(member.id) if member else None,
            "conversation_id": str(conv.id) if conv else None,
            "name": event.name,
            "event_id": event.id,
        }

        # Ensure 1-on-1 direct-staff conversation exists for this attendee
        from apps.message_team.consumers import ensure_default_team_members
        from apps.message_team.models import Conversation
        staff_member = ensure_default_team_members()
        Conversation.objects.get_or_create(
            team_member=staff_member,
            user=auth_user,
            channel_type="direct-staff",
            defaults={"event": event},
        )

        # Send nice confirmation email in background (no OTP) & fire webhook
        if not already_registered:
            send_event_confirmation_email_async(auth_user, event, ticket)
            from apps.core.utils.webhooks import dispatch_webhook
            dispatch_webhook("event.registered", {
                "event_id": event.id,
                "event_name": event.name,
                "ticket_id": ticket.ticket_id,
                "attendee_name": attendee_name,
                "attendee_email": email,
                "registered_at": ticket.created_at.isoformat() if ticket.created_at else None,
            })

        refresh = RefreshToken.for_user(auth_user)
        resp_data = {
            "already_registered": already_registered,
            "otp_required": False,
            "user": {
                "id": auth_user.id,
                "email": auth_user.email,
                "name": attendee_name,
            },
            "tokens": {
                "refresh": str(refresh),
                "access": str(refresh.access_token),
            },
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "ticket": MyTicketDetailSerializer(ticket).data,
            "event_group": event_group_data,
        }

        if already_registered:
            return self.success_response(
                data=resp_data,
                message="You are already registered for this event and added to the event group.",
                status_code=status.HTTP_200_OK,
            )

        return self.created_response(
            data=resp_data,
            message="Registration confirmed! Check your email for confirmation and start chatting in the event group.",
        )


class MyJoinedEventsView(BaseResponseMixin, generics.GenericAPIView):
    """
    Mobile App Endpoint:
    Returns all events the authenticated user is registered for (either via QR scan or admin assignment),
    so newly assigned events appear automatically without scanning a QR code.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from django.db.models import Q
        from apps.tickets.models import Ticket

        user = request.user
        event_ids = list(
            Ticket.objects.filter(
                Q(user=user) | Q(attendee_email__iexact=user.email)
            )
            .exclude(ticket_status="Cancelled")
            .values_list("event_id", flat=True)
            .distinct()
        )
        events = Event.objects.filter(id__in=event_ids).order_by("-created_at", "-id")
        serializer = EventSerializer(events, many=True)
        return self.success_response(
            data=serializer.data,
            message="Joined events retrieved successfully",
        )


class EventAssignMembersView(BaseResponseMixin, generics.GenericAPIView):
    """
    Admin Endpoint:
    Assigns selected users (or all members from a source event) into a target event,
    creating Confirmed tickets, adding them to the target Event Group chat,
    and optionally sending a confirmation email — no QR scan needed.
    """
    serializer_class = EventAssignMembersSerializer
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        if not request.user.is_staff:
            return self.error_response(
                message="Only authorized event admins can assign members to events.",
                status_code=status.HTTP_403_FORBIDDEN,
            )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        target_event = Event.objects.filter(id=data["target_event_id"]).first()
        if not target_event:
            return self.not_found_response(message="Target event not found.")

        from apps.tickets.models import Ticket
        from apps.accounts.models import UserProfile
        from apps.message_team.consumers import ensure_event_group_for_event
        from apps.accounts.utils.send_otp_email import send_event_confirmation_email_async
        import uuid as _uuid

        User = get_user_model()
        candidates = {}  # normalized_email -> {"name": ..., "phone": ..., "user": ...}

        # 1. Source event members if assign_all=True
        if data.get("assign_all") and data.get("source_event_id"):
            source_tickets = Ticket.objects.filter(event_id=data["source_event_id"]).select_related("user")
            for t in source_tickets:
                em = (t.attendee_email or "").strip().lower()
                if em and em not in candidates:
                    candidates[em] = {
                        "name": t.attendee_name or em.split("@")[0].capitalize(),
                        "phone": t.attendee_phone or "",
                        "user": t.user,
                    }

        # 2. Explicit user_ids
        if data.get("user_ids"):
            for u in User.objects.filter(id__in=data["user_ids"]):
                em = (u.email or "").strip().lower()
                if em and em not in candidates:
                    prof_name = getattr(getattr(u, "profile", None), "name", "") or ""
                    candidates[em] = {
                        "name": prof_name or em.split("@")[0].capitalize(),
                        "phone": "",
                        "user": u,
                    }

        # 3. Explicit emails
        for raw_em in data.get("emails", []):
            em = raw_em.strip().lower()
            if em and em not in candidates:
                existing_t = Ticket.objects.filter(attendee_email__iexact=em).first()
                candidates[em] = {
                    "name": (existing_t.attendee_name if existing_t else "") or em.split("@")[0].capitalize(),
                    "phone": existing_t.attendee_phone if existing_t else "",
                    "user": User.objects.filter(email__iexact=em).first(),
                }

        if not candidates:
            return self.error_response(
                message="Please select at least one member or email to assign.",
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        assigned_count = 0
        skipped_count = 0
        send_email_flag = data.get("send_email", True)

        for em, info in candidates.items():
            u = info["user"] or User.objects.filter(email__iexact=em).first()
            if not u:
                u = User.objects.create(email=em, is_active=True)
                u.set_password(f"Pass-{_uuid.uuid4().hex[:12]}!")
                u.save()
            elif not u.is_active:
                u.is_active = True
                u.save(update_fields=["is_active"])

            UserProfile.objects.get_or_create(user=u)

            existing_ticket = Ticket.objects.filter(event=target_event, attendee_email__iexact=em).first()
            if not existing_ticket:
                existing_ticket = Ticket.objects.filter(event=target_event, user=u).first()

            if existing_ticket:
                skipped_count += 1
                continue

            payment_status = "Paid" if target_event.is_free else "Pending Payment"
            new_ticket = Ticket.objects.create(
                event=target_event,
                user=u,
                attendee_name=info["name"],
                attendee_email=em,
                attendee_phone=info["phone"],
                ticket_type="General",
                payment_status=payment_status,
                registration_status="Confirmed",
                ticket_status="Unused",
                access_code=target_event.access_code,
                price_amount=target_event.price,
            )
            assigned_count += 1
            if send_email_flag:
                send_event_confirmation_email_async(u, target_event, new_ticket)

        member, conv = ensure_event_group_for_event(target_event)

        return self.success_response(
            data={
                "target_event_id": target_event.id,
                "target_event_name": target_event.name,
                "assigned_count": assigned_count,
                "skipped_count": skipped_count,
                "event_group": {
                    "id": str(member.id) if member else None,
                    "conversation_id": str(conv.id) if conv else None,
                    "name": target_event.name,
                },
            },
            message=f"Assigned {assigned_count} member(s) to {target_event.name}"
            + (f" ({skipped_count} already in event)" if skipped_count else ""),
        )


class SmartJoinLandingView(generics.GenericAPIView):
    """
    Smart QR / App Download Landing Page:
    GET /join/<token>/
    - If the RealSuccess app is installed, Universal/App Links (or realsuccess://event/<token>) open the app directly.
    - Otherwise, displays the Event details and App Store / Google Play download buttons with deferred referrer token.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, token):
        from django.http import HttpResponse
        from django.conf import settings
        from django.utils.html import escape
        from urllib.parse import quote

        clean_token = (token or "").strip().rstrip("/")
        event = (
            Event.objects.filter(qr_registration_token__iexact=clean_token).first()
            or Event.objects.filter(access_code__iexact=clean_token).first()
        )
        qr_token = event.qr_registration_token if event else clean_token
        event_name = escape(event.name if event else "RealSuccess Event")
        event_venue = escape(event.venue if (event and event.venue) else "Event Venue")
        event_date = ""
        if event and event.start_date:
            if event.end_date and event.end_date != event.start_date:
                event_date = f"{event.start_date.strftime('%d %b %Y')} - {event.end_date.strftime('%d %b %Y')}"
            else:
                event_date = event.start_date.strftime("%d %B %Y")

        deep_link = f"realsuccess://event/{escape(qr_token)}"
        ios_url = getattr(settings, "IOS_APP_STORE_URL", "https://apps.apple.com/")
        android_base = getattr(settings, "ANDROID_PLAY_STORE_URL", "https://play.google.com/store/apps")
        sep = "&" if "?" in android_base else "?"
        android_url = f"{android_base}{sep}referrer={quote(f'qr_token={qr_token}')}"

        html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{event_name} — RealSuccess</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #f3f6fb; margin: 0; padding: 24px; display: flex; align-items: center; justify-content: center; min-height: 100vh; color: #111827; }}
    .card {{ background: #fff; border-radius: 24px; max-width: 420px; width: 100%; padding: 32px 24px; box-shadow: 0 20px 45px rgba(15, 23, 42, 0.08); text-align: center; }}
    .badge {{ display: inline-block; background: #e0edff; color: #1d4ed8; font-size: 12px; font-weight: 700; padding: 6px 14px; border-radius: 999px; margin-bottom: 14px; }}
    h1 {{ font-size: 22px; margin: 0 0 8px; }}
    .meta {{ color: #6b7280; font-size: 14px; margin: 4px 0; }}
    .btn {{ display: block; width: 100%; box-sizing: border-box; padding: 14px 18px; border-radius: 999px; font-weight: 600; font-size: 15px; text-decoration: none; margin-top: 12px; }}
    .btn-primary {{ background: #1d4ed8; color: #fff; }}
    .btn-secondary {{ background: #111827; color: #fff; }}
    .btn-outline {{ background: #f8fafc; color: #111827; border: 1px solid #e2e8f0; }}
    .note {{ font-size: 12px; color: #9ca3af; margin-top: 18px; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="badge">RealSuccess Event Pass</div>
    <h1>{event_name}</h1>
    <p class="meta">{escape(event_date)}</p>
    <p class="meta">{event_venue}</p>
    <a class="btn btn-primary" href="{deep_link}">Open in RealSuccess App</a>
    <a class="btn btn-secondary" href="{ios_url}">Download on App Store (iOS)</a>
    <a class="btn btn-outline" href="{android_url}">Get it on Google Play (Android)</a>
    <p class="note">Once installed, your event will load automatically.</p>
  </div>
  <script>
    setTimeout(function() {{ window.location.href = "{deep_link}"; }}, 300);
  </script>
</body>
</html>"""
        return HttpResponse(html, content_type="text/html")


class AppleAppSiteAssociationView(generics.GenericAPIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        from django.http import JsonResponse
        from django.conf import settings
        app_id = getattr(settings, "IOS_APP_ID", "TEAMID.com.realsuccess.app")
        return JsonResponse({
            "applinks": {
                "apps": [],
                "details": [
                    {
                        "appID": app_id,
                        "paths": ["/join/*"],
                    }
                ],
            }
        })


class AndroidAssetLinksView(generics.GenericAPIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        from django.http import JsonResponse
        from django.conf import settings
        pkg = getattr(settings, "ANDROID_PACKAGE_NAME", "com.realsuccess.app")
        raw_fps = getattr(settings, "ANDROID_SHA256_FINGERPRINTS", "") or ""
        fps = [fp.strip() for fp in raw_fps.split(",") if fp.strip()]
        return JsonResponse([
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": pkg,
                    "sha256_cert_fingerprints": fps,
                },
            }
        ], safe=False)
