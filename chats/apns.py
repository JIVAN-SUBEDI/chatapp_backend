"""
VoIP pushes: straight to Apple (FCM can't send them). They wake the iPhone app,
which shows the native CallKit ring, even when locked.

Apple punishes apps that receive a VoIP push and don't show a call, so use this
ONLY for a real incoming call. Call endings go through FCM.
"""
import logging
import threading
import time
from pathlib import Path

import httpx
import jwt
from django.conf import settings

from .models import UserFCMToken

logger = logging.getLogger(__name__)

PRODUCTION = "https://api.push.apple.com"
SANDBOX = "https://api.sandbox.push.apple.com"      # builds run from Xcode

JWT_LIFETIME = 50 * 60          # Apple accepts 20–60 minutes
_jwt_lock = threading.Lock()
_jwt_cache = {"token": None, "made_at": 0}


def _provider_token():
    """Signed login for Apple, cached: they reject servers that re-sign often."""
    with _jwt_lock:
        now = time.time()
        if not _jwt_cache["token"] or now - _jwt_cache["made_at"] > JWT_LIFETIME:
            key = Path(settings.APNS_KEY_PATH).read_text()
            _jwt_cache["token"] = jwt.encode(
                {"iss": settings.APNS_TEAM_ID, "iat": int(now)},
                key, algorithm="ES256", headers={"kid": settings.APNS_KEY_ID},
            )
            _jwt_cache["made_at"] = now
        return _jwt_cache["token"]


def _forget_provider_token():
    with _jwt_lock:
        _jwt_cache["token"] = None


def _payload(call_data):
    group = bool(call_data.get("is_group_call"))
    caller = str(call_data.get("caller_name") or "Someone")
    return {
        "type": "call_invite",
        "call_id": str(call_data.get("call_id", "")),
        "conversation_id": str(call_data.get("conversation_id", "")),
        "caller_name": caller,
        "title": (call_data.get("conversation_name") or "Group call") if group else caller,
        "is_video": bool(call_data.get("is_video_call")),
        "is_group": group,
        "avatar": str(call_data.get("caller_avatar") or ""),
    }


def _post(client, host, voip_token, payload):
    """Returns (status, reason)."""
    response = client.post(
        f"{host}/3/device/{voip_token}",
        headers={
            "authorization": f"bearer {_provider_token()}",
            "apns-topic": f"{settings.APNS_BUNDLE_ID}.voip",
            "apns-push-type": "voip",
            "apns-priority": "10",
            "apns-expiration": "0",      # now or never: no late rings
        },
        json=payload,
    )
    if response.status_code == 200:
        return 200, ""
    try:
        return response.status_code, response.json().get("reason", "")
    except ValueError:
        return response.status_code, ""


def send_voip_push(*, voip_token, call_data):
    """True if Apple accepted it. On False the caller should use FCM instead."""
    try:
        payload = _payload(call_data)
        with httpx.Client(http2=True, timeout=5) as client:
            status, reason = _post(client, PRODUCTION, voip_token, payload)
            first = (status, reason)
            if status == 403 or reason == "BadDeviceToken":
                # Tokens of development builds only exist on Apple's sandbox. A
                # 403 can also mean our key is for the other environment.
                logger.warning("VoIP push: production said %s %s, trying sandbox", *first)
                status, reason = _post(client, SANDBOX, voip_token, payload)
    except FileNotFoundError:
        logger.error("VoIP push skipped, APNs key not found: %s", settings.APNS_KEY_PATH)
        return False
    except Exception:
        logger.exception("VoIP push failed")
        return False

    if status == 200:
        print("✅ VOIP PUSH SENT:", voip_token[:8])
        return True

    logger.error("VoIP push rejected by Apple: %s %s", status, reason)
    # Only a token unknown to BOTH servers is bad. If production refused our key
    # (403), the sandbox's BadDeviceToken says nothing about a production token.
    if status == 410 or (reason == "BadDeviceToken" and first[1] == "BadDeviceToken"):
        forget_voip_token(voip_token)
    elif 403 in (status, first[0]):
        _forget_provider_token()
    return False


# ═════════════════════════════ stored tokens ═════════════════════════════
def forget_voip_token(voip_token):
    UserFCMToken.objects.filter(voip_token=voip_token).update(voip_token=None)
    UserFCMToken.objects.filter(token=None, voip_token=None).delete()
