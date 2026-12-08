import logging
import threading
from django.template.loader import render_to_string
from django.core.mail import EmailMultiAlternatives
from django.conf import settings
from apps.core.utils.brevo_service import BrevoEmailService

logger = logging.getLogger(__name__)


def _deliver_email(to_email, to_name, subject, html_content, text_content):
    if getattr(settings, "BREVO_API_KEY", None):
        brevo_service = BrevoEmailService()
        res = brevo_service.send_transactional_email(
            to_email=to_email,
            to_name=to_name or (to_email.split("@")[0] if to_email else "Attendee"),
            subject=subject,
            html_content=html_content,
            text_content=text_content,
        )
        if res is not None:
            return res

    try:
        email = EmailMultiAlternatives(
            subject=subject,
            body=text_content,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[to_email],
        )
        email.attach_alternative(html_content, "text/html")
        return email.send(fail_silently=False)
    except Exception as e:
        print(f"❌ [EMAIL DELIVERY ERROR] Failed to deliver email to {to_email}: {e}", flush=True)
        logger.error(f"Failed to send email to {to_email}: {e}")
        return None


def send_event_confirmation_email(user, event, ticket=None):
    """
    Sends a clean Event Registration Confirmation email (no OTP).
    """
    if not user or not getattr(user, "email", None):
        return None

    to_name = ""
    if hasattr(user, "profile") and user.profile and getattr(user.profile, "name", None):
        to_name = user.profile.name
    if not to_name and ticket and getattr(ticket, "attendee_name", None):
        to_name = ticket.attendee_name
    if not to_name:
        to_name = user.email.split("@")[0].replace(".", " ").capitalize()

    event_name = event.name if event else "RealSuccess Event"
    venue = event.venue if event else "RealSuccess Center"
    date_str = (
        f"{event.start_date.strftime('%d %b %Y')} - {event.end_date.strftime('%d %b %Y')}"
        if (event and event.end_date and event.end_date != event.start_date)
        else (event.start_date.strftime("%d %B %Y") if event and event.start_date else "Upcoming")
    )
    start_time_str = event.start_time.strftime("%I:%M %p").lstrip("0") if (event and event.start_time) else "9:00 AM"
    check_in_str = event.check_in_time.strftime("%I:%M %p").lstrip("0") if event else "8:30 AM"
    ticket_code = ticket.ticket_id if ticket else "Confirmed"

    subject = f"You're In! {event_name} Registration Confirmed"
    text_content = (
        f"Hi {to_name},\n\n"
        f"Welcome to {event_name}! Your registration is confirmed and you have been added to the {event_name} Event Group chat in the app.\n\n"
        f"Event Details:\n"
        f"- Event: {event_name}\n"
        f"- Date: {date_str}\n"
        f"- Start Time: {start_time_str} (Check-in opens at {check_in_str})\n"
        f"- Venue: {venue}\n"
        f"- Ticket ID: {ticket_code}\n\n"
        f"We look forward to seeing you there!\n"
        f"RealSuccess Team"
    )
    html_content = f"""
    <div style="font-family: Arial, sans-serif; max-width: 560px; margin: 0 auto; padding: 24px; background: #f8fafc; border-radius: 16px;">
      <div style="background: #ffffff; padding: 28px; border-radius: 14px; border: 1px solid #e2e8f0;">
        <h2 style="color: #0f172a; margin-top: 0;">You're Confirmed for {event_name}!</h2>
        <p style="color: #475569; font-size: 15px; line-height: 1.6;">
          Hi <strong>{to_name}</strong>,
        </p>
        <p style="color: #475569; font-size: 15px; line-height: 1.6;">
          Thank you for scanning in! Your spot for <strong>{event_name}</strong> is confirmed, and you've been automatically added to the <strong>{event_name}</strong> group chat in the RealSuccess app.
        </p>
        <div style="background: #f1f5f9; padding: 16px; border-radius: 12px; margin: 20px 0; font-size: 14px; color: #1e293b;">
          <p style="margin: 6px 0;"><strong>Event:</strong> {event_name}</p>
          <p style="margin: 6px 0;"><strong>Date:</strong> {date_str}</p>
          <p style="margin: 6px 0;"><strong>Start Time:</strong> {start_time_str} (Check-in opens {check_in_str})</p>
          <p style="margin: 6px 0;"><strong>Venue:</strong> {venue}</p>
          <p style="margin: 6px 0;"><strong>Ticket ID:</strong> <code>{ticket_code}</code></p>
        </div>
        <p style="color: #64748b; font-size: 13px; margin-bottom: 0;">
          See you soon,<br/><strong>The RealSuccess Team</strong>
        </p>
      </div>
    </div>
    """

    print(f"📧 [CONFIRMATION EMAIL] Sending event confirmation to {user.email} for '{event_name}'", flush=True)
    return _deliver_email(user.email, to_name, subject, html_content, text_content)


def send_event_confirmation_email_async(user, event, ticket=None):
    threading.Thread(
        target=send_event_confirmation_email,
        args=(user, event, ticket),
        daemon=True,
    ).start()


def send_otp_email(user, otp_code, purpose):
    """
    Sends verification or password reset OTP emails using Brevo if configured,
    or falls back to Django standard email backend (e.g. smtp4dev in development).
    """
    subject = (
        "Verification Code" if purpose == "verification" else "Password Reset Code"
    )

    context = {
        "user": user,
        "otp": otp_code,
        "purpose": purpose,
        "valid_minutes": 10
    }

    text_content = render_to_string("accounts/otp_email.txt", context)
    html_content = render_to_string("accounts/otp_email.html", context)

    # Always log OTP to server console/logs so it is immediately visible in docker logs
    print(f"\n========================================\n🔑 [OTP CODE] Purpose: {purpose.upper()} | Email: {user.email} | OTP: {otp_code}\n========================================\n", flush=True)
    logger.info(f"🔑 [OTP CODE] Purpose: {purpose} | Email: {user.email} | OTP: {otp_code}")

    # 1. Try Brevo if API key is provided
    if getattr(settings, 'BREVO_API_KEY', None):
        brevo_service = BrevoEmailService()
        to_name = ''
        if hasattr(user, 'profile') and user.profile and getattr(user.profile, 'name', None):
            to_name = user.profile.name
        if not to_name:
            to_name = user.email.split('@')[0] if user.email else 'User'
        res = brevo_service.send_transactional_email(
            to_email=user.email,
            to_name=to_name,
            subject=subject,
            html_content=html_content,
            text_content=text_content
        )
        if res is not None:
            return res

    # 2. Fallback to standard Django mail
    try:
        email = EmailMultiAlternatives(
            subject=subject,
            body=text_content,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[user.email],
        )
        email.attach_alternative(html_content, "text/html")
        return email.send(fail_silently=False)
    except Exception as e:
        print(f"❌ [EMAIL DELIVERY ERROR] Failed to deliver email to {user.email}: {e}", flush=True)
        logger.error(f"Failed to send email to {user.email}: {e}")
        return None
