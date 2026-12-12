"""
User-level blocking.

UserBlock is the source of truth. For private chats the block is mirrored onto
ConversationMember.is_blocked, because calls, pushes and the app's UI read it.
Blocked people who share a group still see each other there.
"""
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

from .models import Conversation, ConversationMember, UserBlock

User = get_user_model()


def blocked_ids(user_id):
    """Ids of everyone `user_id` blocked or was blocked by."""
    ids = set()
    for blocker, blocked in UserBlock.objects.filter(
        Q(blocker_id=user_id) | Q(blocked_id=user_id)
    ).values_list("blocker_id", "blocked_id"):
        ids.add(blocked if blocker == int(user_id) else blocker)
    return ids


def is_blocked_between(a, b):
    return UserBlock.objects.filter(
        Q(blocker_id=a, blocked_id=b) | Q(blocker_id=b, blocked_id=a)
    ).exists()


def can_signal(user_id, target_id):
    """May user_id ring / signal target_id directly?"""
    try:
        ids = {int(user_id), int(target_id)}
    except (TypeError, ValueError):
        return False
    if User.objects.filter(id__in=ids, is_active=True).count() != len(ids):
        return False
    return not is_blocked_between(user_id, target_id)


def private_conversations(a, b):
    return (
        Conversation.objects.filter(type=Conversation.PRIVATE)
        .filter(members__user=a)
        .filter(members__user=b)
        .distinct()
    )


def block_user(blocker, target):
    """Returns the private conversations whose state changed."""
    from . import call_service as cs  # local import: call_service imports us

    conversations = list(private_conversations(blocker, target))
    cs.leave_active_calls(blocker, [c.id for c in conversations])
    with transaction.atomic():
        UserBlock.objects.get_or_create(blocker=blocker, blocked=target)
        ConversationMember.objects.filter(
            conversation__in=conversations, user=target
        ).update(is_blocked=True, blocked_by=blocker)
    return conversations


def unblock_user(blocker, target):
    """Returns the private conversations whose state changed."""
    conversations = list(private_conversations(blocker, target))
    with transaction.atomic():
        UserBlock.objects.filter(blocker=blocker, blocked=target).delete()
        ConversationMember.objects.filter(
            conversation__in=conversations, user=target, blocked_by=blocker
        ).update(is_blocked=False, blocked_by=None)
    return conversations


def send_denied_reason(user_id, conversation_id):
    """Why this user can't write in this conversation, or None if they can."""
    member = (
        ConversationMember.objects.select_related("conversation", "user")
        .filter(conversation_id=conversation_id, user_id=user_id)
        .first()
    )
    if not member or not member.user.is_active:
        return "You are not a member"
    if member.is_blocked:
        return "You are blocked in this chat"
    if member.conversation.type == Conversation.PRIVATE:
        other = (
            ConversationMember.objects.select_related("user")
            .filter(conversation_id=conversation_id)
            .exclude(user_id=user_id)
            .first()
        )
        if other and other.user.deleted_at:
            return "This account was deleted"
        if other and other.is_blocked:
            return "Unblock this user to send a message"
    return None
