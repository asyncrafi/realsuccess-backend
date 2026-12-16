import json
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


def dispatch_webhook(event_type: str, payload: dict):
    """
    Dispatches a non-blocking JSON webhook POST to all configured WEBHOOK_URLS.
    """
    raw_urls = getattr(settings, "WEBHOOK_URLS", "") or ""
    urls = [u.strip() for u in str(raw_urls).split(",") if u.strip()]
    if not urls:
        return

    body = json.dumps({
        "event": event_type,
        "timestamp": timezone.now().isoformat(),
        "data": payload,
    }).encode("utf-8")

    for url in urls:
        threading.Thread(target=_send_webhook_request, args=(url, body), daemon=True).start()
