"""What the chat list shows for a conversation: its newest message and how many
the viewer hasn't read."""
from django.db.models import Count, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from .models import ConversationMember, Message

ReadMark = Message.read_by.through

# Reactions are stored as messages with no text. The app draws them on the
# message they belong to, so they are neither a preview nor unread.
IS_REACTION = Q(message_type=Message.REACTION) | Q(
    reaction_to__isnull=False, reaction__gt=""
)


def last_visible_message(conversation):
    """Newest message. Only if every message was deleted, the newest deleted one
    (the app shows "message deleted"). None for a chat nobody wrote in."""
    messages = (
        conversation.messages.exclude(IS_REACTION)
        .select_related("sender").prefetch_related("attachments")
        .order_by("-created_at", "-id")
    )
    return messages.filter(is_deleted=False).first() or messages.first()


def with_unread_count(conversations, user):
    """Adds .unread_count for `user`, in the same query.

    Counts what others sent after the last message the user read or sent, so a
    gap in read_by further back can't leave a badge stuck. Someone added to a
    group doesn't start with its whole history unread."""
    last_read = (
        Message.objects.filter(conversation=OuterRef("pk"), read_by=user)
        .order_by("-id").values("id")[:1]
    )
    joined_at = ConversationMember.objects.filter(
        conversation=OuterRef("pk"), user=user
    ).values("joined_at")[:1]
    unread = (
        Message.objects.filter(
            conversation=OuterRef("pk"),
            is_deleted=False,
            id__gt=Coalesce(OuterRef("last_read_id"), 0),
            created_at__gte=OuterRef("my_joined_at"),
        )
        .exclude(IS_REACTION).exclude(sender=user)
        .order_by().values("conversation").annotate(n=Count("pk")).values("n")
    )
    return conversations.annotate(
        last_read_id=Subquery(last_read), my_joined_at=Subquery(joined_at),
    ).annotate(
        unread_count=Coalesce(Subquery(unread, output_field=IntegerField()), 0)
    )


def mark_read_up_to(user, message):
    """Reading a message means everything before it in the chat is read too."""
    unread = (
        Message.objects.filter(conversation_id=message.conversation_id, id__lte=message.id)
        .exclude(read_by=user).values_list("id", flat=True)
    )
    ReadMark.objects.bulk_create(
        [ReadMark(message_id=pk, user_id=user.pk) for pk in unread.iterator()],
        batch_size=500, ignore_conflicts=True,
    )
