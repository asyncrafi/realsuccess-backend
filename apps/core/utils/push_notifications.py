import json
import os
import threading
from django.conf import settings

_firebase_app = None
_firebase_init_attempted = False


def _get_firebase_app():
    global _firebase_app, _firebase_init_attempted
    if _firebase_app is not None:
        return _firebase_app
    if _firebase_init_attempted:
        return None
    _firebase_init_attempted = True

    try:
        import firebase_admin
        from firebase_admin import credentials

        if firebase_admin._apps:
            _firebase_app = firebase_admin.get_app()
            return _firebase_app

        cred_json = os.environ.get("FIREBASE_CREDENTIALS_JSON", "").strip()
        cred_path = os.environ.get(
            "FIREBASE_CREDENTIALS_PATH",
            os.path.join(str(settings.BASE_DIR), "firebase-service-account.json"),
        )

        if cred_json:
            cred = credentials.Certificate(json.loads(cred_json))
            _firebase_app = firebase_admin.initialize_app(cred)
        elif cred_path and os.path.exists(cred_path):
            cred = credentials.Certificate(cred_path)
            _firebase_app = firebase_admin.initialize_app(cred)
        else:
            print("ℹ️ [FCM] No Firebase service account configured yet; skipping push send.", flush=True)
            return None

        return _firebase_app
    except Exception as exc:
        print(f"⚠️ [FCM Init Warning] {exc}", flush=True)
        return None


def _send_fcm_worker(tokens: list, title: str, body: str, data: dict):
    app = _get_firebase_app()
    if not app or not tokens:
        return

    try:
        import datetime
        from firebase_admin import messaging

        str_data = {str(k): str(v) for k, v in (data or {}).items()}
        msg_type = str_data.get("type", "")
        is_call_signal = msg_type in ("call_offer", "call_end", "call_reject")

        for token in tokens:
            if is_call_signal:
                # Data-only on Android so firebaseBackgroundMessageHandler wakes
                # even when the phone is locked or app is killed.
                if title:
                    str_data.setdefault("title", title)
                if body:
                    str_data.setdefault("body", body)
                apns_aps = (
                    messaging.Aps(
                        alert=messaging.ApsAlert(title=title, body=body),
                        sound="default",
                        content_available=True,
                    )
                    if msg_type == "call_offer"
                    else messaging.Aps(content_available=True)
                )
                apns_headers = {
                    "apns-priority": "10" if msg_type == "call_offer" else "5",
                    "apns-push-type": "alert" if msg_type == "call_offer" else "background",
                }
                msg = messaging.Message(
                    data=str_data,
                    token=token,
                    android=messaging.AndroidConfig(
                        priority="high",
                        ttl=datetime.timedelta(seconds=45),
                        direct_boot_ok=True,
                    ),
                    apns=messaging.APNSConfig(
                        headers=apns_headers,
                        payload=messaging.APNSPayload(aps=apns_aps),
                    ),
                )
            else:
                msg = messaging.Message(
                    notification=messaging.Notification(title=title, body=body),
                    data=str_data,
                    token=token,
                    android=messaging.AndroidConfig(
                        priority="high",
                        notification=messaging.AndroidNotification(sound="default"),
                    ),
                    apns=messaging.APNSConfig(
                        headers={"apns-priority": "10"},
                        payload=messaging.APNSPayload(
                            aps=messaging.Aps(sound="default"),
                        ),
                    ),
                )
            try:
                resp = messaging.send(msg, app=app)
                print(f"✅ [FCM Sent] type={msg_type or 'general'} id={resp}", flush=True)
            except Exception as send_err:
                print(f"⚠️ [FCM Send Warning] type={msg_type or 'general'} err={send_err}", flush=True)
    except Exception as exc:
        print(f"⚠️ [FCM Worker Error] {exc}", flush=True)


def send_push_to_users(user_ids, title: str, body: str, data: dict = None):
    """
    Sends FCM push notifications asynchronously to all users in `user_ids` who have registered an fcm_token.
    """
    if not user_ids:
        return
    try:
        from apps.accounts.models import UserProfile

        tokens = list(
            UserProfile.objects.filter(user_id__in=list(user_ids))
            .exclude(fcm_token="")
            .values_list("fcm_token", flat=True)
            .distinct()
        )
        if not tokens:
            return
        threading.Thread(
            target=_send_fcm_worker,
            args=(tokens, title, body, data or {}),
            daemon=True,
        ).start()
    except Exception as exc:
        print(f"⚠️ [FCM Query Error] {exc}", flush=True)
