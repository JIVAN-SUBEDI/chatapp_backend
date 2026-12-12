"""Account deletion."""
import logging

from django.db import transaction
from django.utils import timezone

from chats import call_service as cs
from chats.models import (
    Conversation,
    ConversationMember,
    UserBlock,
    UserFCMToken,
)
from chats.realtime import notify_conversation, notify_users
from chats.serializers import ConversationSerializer

from .models import DELETED_NAME, PhoneChangeOTP, User

logger = logging.getLogger(__name__)


def _conversation_files(conversation):
    files = [conversation.image]
    for message in conversation.messages.prefetch_related("attachments"):
        files += [message.media, message.thumbnail]
        for attachment in message.attachments.all():
            files += [attachment.file, attachment.thumbnail]
    return [f for f in files if f]


def delete_account(user, request=None):
    """
    Erases the person but keeps the (now anonymous) row.

    Removing the row would cascade into every message and call they were part
    of, wiping other people's history. Instead name, phone, photo, bio, push
    tokens and blocks are erased, they leave all groups, and what they wrote
    stays under "Deleted account". The phone number is free to sign up again.
    """
    cs.leave_active_calls(user)

    files = []
    remaining = []
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user.pk)

        for conversation in list(
            Conversation.objects.filter(members__user=user).distinct()
        ):
            members = ConversationMember.objects.filter(conversation=conversation)
            others = members.exclude(user=user).filter(user__deleted_at__isnull=True)

            if not others.exists():
                # Nobody is left to read it.
                files += _conversation_files(conversation)
                conversation.delete()
                continue

            if conversation.type == Conversation.GROUP:
                members.filter(user=user).delete()
                active = others.filter(is_blocked=False)
                if not active.filter(is_admin=True).exists():
                    heir = active.order_by("joined_at", "id").first()
                    if heir:
                        heir.is_admin = True
                        heir.save(update_fields=["is_admin"])
            else:
                members.update(is_blocked=False, blocked_by=None)
                members.filter(user=user).update(nickname=None)
            remaining.append(conversation.id)

        UserBlock.objects.filter(blocker=user).delete()
        UserBlock.objects.filter(blocked=user).delete()
        UserFCMToken.objects.filter(user=user).delete()
        PhoneChangeOTP.objects.filter(user=user).delete()
        user.groups.clear()
        user.user_permissions.clear()

        if user.profile_picture:
            files.append(user.profile_picture)

        user.phone = f"deleted-{user.pk}"
        user.full_name = DELETED_NAME
        user.bio = ""
        user.profile_picture = None
        user.otp_hash = None
        user.otp_expires_at = None
        user.otp_attempts = 0
        user.hide_phone = True
        user.is_active = False          # every issued token stops working
        user.is_staff = False
        user.is_superuser = False
        user.deleted_at = timezone.now()
        user.save()

    # The account is gone at this point; nothing below may fail the request.
    for file in files:
        try:
            file.storage.delete(file.name)
        except Exception:
            logger.exception("Could not delete a file of a deleted account")
    try:
        # RealtimeConsumer closes the socket when it sees this event.
        notify_users([user.pk], "account_deleted", {"user_id": user.pk})
        for conversation in Conversation.objects.filter(id__in=remaining):
            notify_conversation(
                conversation.id, "conversation_updated",
                ConversationSerializer(conversation, context={"request": request}).data,
                include_blocked=True,
            )
    except Exception:
        logger.exception("Could not broadcast deletion of user %s", user.pk)
