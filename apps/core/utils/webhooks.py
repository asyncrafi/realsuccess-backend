import json
import re
import threading
import urllib.request
from django.conf import settings
from django.utils import timezone


def _send_webhook_request(url: str, body: bytes):
    try:
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "RealSuccess-Webhook/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            _ = resp.status
    except Exception as exc:
        print(f"⚠️ [Webhook Error] {url}: {exc}", flush=True)


def _get_all_webhook_urls():
    urls = []
    raw_env = getattr(settings, "WEBHOOK_URLS", "") or ""
    urls.extend(re.split(r"[\s,]+", str(raw_env)))

    try:
        from apps.content_settings.models import LegalDocument
        doc = LegalDocument.objects.first()
        if doc and doc.webhook_urls:
            urls.extend(re.split(r"[\s,]+", str(doc.webhook_urls)))
    except Exception:
        pass

    seen = set()
    cleaned = []
    for u in urls:
        u = u.strip()
        if u and (u.startswith("http://") or u.startswith("https://")) and u not in seen:
            seen.add(u)
            cleaned.append(u)
    return cleaned


def dispatch_webhook(event_type: str, payload: dict):
    """
    Dispatches a non-blocking JSON webhook POST to all configured CRM/Zapier Webhook URLs.
    """
    urls = _get_all_webhook_urls()
    if not urls:
        return

    body = json.dumps({
        "event": event_type,
        "timestamp": timezone.now().isoformat(),
        "data": payload,
    }).encode("utf-8")

    for url in urls:
        threading.Thread(target=_send_webhook_request, args=(url, body), daemon=True).start()
