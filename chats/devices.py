"""
Push tokens. One UserFCMToken row = one device, holding its FCM token and, on
iPhones with a CallKit build, its VoIP token.

Both have to be on the SAME row: a device that rings through VoIP must not also
get the FCM call banner. The app posts them in separate requests, in any order,
and the VoIP request may not say which device it is from.
"""
from django.db import transaction

from .models import UserFCMToken


@transaction.atomic
def save_tokens(user, token=None, voip_token=None, device_id=None, platform=None):
    devices = UserFCMToken.objects
    ios = str(platform or "").lower() == "ios"
    row = None

    if token:
        row, _ = devices.update_or_create(
            token=token,
            defaults={
                "user": user, "device_id": device_id,
                "platform": platform, "is_active": True,
            },
        )
        # Find this iPhone's VoIP token if an older row still has it.
        # (Only iOS: Android's device_id is not unique per phone.)
        if ios and device_id:
            older = devices.filter(
                device_id=device_id, voip_token__isnull=False
            ).exclude(pk=row.pk)
            # Another user's row means someone else logged in on this phone:
            # it must stop ringing for them, and the app re-posts for this user.
            mine = older.filter(user=user).first()
            older.update(voip_token=None)
            if mine and not row.voip_token and not voip_token:
                voip_token = mine.voip_token
        # The VoIP token arrived first and was waiting for its FCM token.
        if ios and not row.voip_token and not voip_token:
            waiting = devices.filter(
                user=user, token=None, device_id=None, voip_token__isnull=False
            ).first()
            if waiting:
                voip_token = waiting.voip_token

    if voip_token:
        current = devices.filter(voip_token=voip_token).first()
        if row is None and device_id:
            row = devices.filter(
                user=user, device_id=device_id, platform__iexact="ios"
            ).order_by("-updated_at").first()
        if row is None and current and current.user_id == user.id:
            row = current
        if row is None and not device_id:
            # Best guess: the iPhone that checked in last.
            row = devices.filter(
                user=user, platform__iexact="ios",
                token__isnull=False, voip_token=None,
            ).order_by("-updated_at").first()

        # First take it off any other row: the column is unique.
        devices.filter(voip_token=voip_token).exclude(
            pk=row.pk if row else None
        ).update(voip_token=None)
        if row is None:
            row = UserFCMToken(user=user, device_id=device_id, platform="ios")
        row.voip_token = voip_token
        row.save()

    devices.filter(token=None, voip_token=None).delete()


def delete_tokens(user, token=None, voip_token=None, device_id=None):
    """Logout: this device gets nothing any more."""
    mine = UserFCMToken.objects.filter(user=user)
    deleted = 0
    for field, value in (
        ("token", token), ("voip_token", voip_token), ("device_id", device_id),
    ):
        if value:
            deleted += mine.filter(**{field: value}).delete()[0]
    return deleted
