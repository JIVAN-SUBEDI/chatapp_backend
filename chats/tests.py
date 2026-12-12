import json
import tempfile
from unittest.mock import patch

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from .consumers import ChatConsumer
from .models import (
    CallParticipant,
    CallSession,
    Conversation,
    ConversationMember,
    Message,
    Report,
    UserBlock,
    UserFCMToken,
)
from .realtime_counsumers import RealtimeConsumer

User = get_user_model()

A, B, C = "+9779811111111", "+9779822222222", "+9779833333333"


@override_settings(
    CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}},
    MEDIA_ROOT=tempfile.mkdtemp(),
)
class Base(TransactionTestCase):
    def setUp(self):
        self.a = User.objects.create_user(A, "Asha")
        self.b = User.objects.create_user(B, "Bina")
        self.c = User.objects.create_user(C, "Chand")

    def api(self, user):
        client = APIClient()
        client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}"
        )
        return client

    def private(self, x, y):
        res = self.api(x).post("/api/chat/private/start/", {"user_id": y.id}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        return res.data["id"]

    def group(self, owner, *others):
        res = self.api(owner).post(
            "/api/chat/groups/create/", {"name": "G", "member_ids": [u.id for u in others]}
        )
        self.assertEqual(res.status_code, 201, res.data)
        return res.data["id"]

    def send(self, user, conv, text="hi"):
        return self.api(user).post(
            f"/api/chat/conversations/{conv}/send/", {"text": text}, format="json"
        )


class HiddenPhoneTests(Base):
    def test_everything_others_receive_is_masked(self):
        conv, group = self.private(self.a, self.b), self.group(self.a, self.b, self.c)
        with patch("chats.views.notify_conversation") as notify:
            sent = self.send(self.a, conv)
        self.send(self.a, group)
        bob = self.api(self.b)
        blobs = {
            "send": sent.data,
            "broadcast": [c.args for c in notify.call_args_list],
            "conversations": bob.get("/api/chat/conversations/").data,
            "messages": bob.get(f"/api/chat/conversations/{group}/messages/").data,
            "search": bob.get("/api/chat/search-user/", {"phone": A}).data,
        }
        for name, blob in blobs.items():
            text = json.dumps(blob, default=str, ensure_ascii=False)
            self.assertNotIn(A[1:], text, name)
            self.assertIn("••••1111", text, name)

    def test_find_and_start_chat_by_full_number_only(self):
        bob = self.api(self.b)
        self.assertEqual(bob.get("/api/chat/search-user/", {"phone": A}).data["id"], self.a.id)
        self.assertEqual(bob.get("/api/chat/search-user/", {"phone": "1111"}).status_code, 404)
        res = bob.post("/api/chat/private/start/", {"phone": A}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertNotIn(A, json.dumps(res.data, default=str))

    def test_toggle(self):
        me = self.api(self.a)
        self.assertEqual(me.get("/api/accounts/me/").data["phone"], A)
        self.assertTrue(me.get("/api/accounts/me/").data["hide_phone"])
        # Multipart, like the app sends it.
        res = me.patch("/api/accounts/profile/edit/", {"hide_phone": "false"})
        self.assertFalse(res.data["user"]["hide_phone"])
        found = self.api(self.b).get("/api/chat/search-user/", {"phone": A}).data
        self.assertEqual(found["phone_number"], A)
        self.assertEqual(
            me.patch("/api/accounts/profile/edit/", {"hide_phone": "x"}).status_code, 400)

    def test_nameless_user_does_not_leak_number(self):
        User.objects.filter(id=self.a.id).update(full_name="")
        self.private(self.a, self.b)
        data = self.api(self.b).get("/api/chat/conversations/").data
        self.assertNotIn(A, json.dumps(data, default=str))


class BlockTests(Base):
    def block(self, x, y):
        return self.api(x).post("/api/chat/blocks/", {"user_id": y.id}, format="json")

    def test_block_and_unblock(self):
        conv = self.private(self.a, self.b)
        old = self.send(self.b, conv).data["id"]
        self.assertEqual(self.block(self.a, self.b).status_code, 200)
        self.assertEqual([u["id"] for u in self.api(self.a).get("/api/chat/blocks/").data], [self.b.id])

        self.assertEqual(self.send(self.b, conv).status_code, 403)
        self.assertEqual(self.send(self.a, conv).status_code, 403)
        self.assertEqual(
            self.api(self.b).patch(f"/api/chat/messages/{old}/edit/", {"text": "x"}).status_code, 403)
        self.assertEqual(
            self.api(self.b).get("/api/chat/search-user/", {"phone": A}).status_code, 404)
        self.assertTrue(
            self.api(self.a).get("/api/chat/search-user/", {"phone": B}).data["is_blocked"])
        call = self.api(self.b).post("/api/chat/calls/start/", {"conversation_id": conv})
        self.assertGreaterEqual(call.status_code, 400)

        # The blocked side can't lift it.
        self.api(self.b).delete(f"/api/chat/blocks/{self.a.id}/")
        self.assertEqual(self.send(self.b, conv).status_code, 403)

        self.api(self.a).delete(f"/api/chat/blocks/{self.b.id}/")
        self.assertEqual(self.send(self.b, conv).status_code, 201)

    def test_block_without_chat_prevents_start_and_group_add(self):
        self.block(self.a, self.b)
        for who, other, code in ((self.b, self.a, 404), (self.a, self.b, 403)):
            res = self.api(who).post("/api/chat/private/start/", {"user_id": other.id}, format="json")
            self.assertEqual(res.status_code, code)
        group = self.group(self.b, self.a, self.c)
        ids = set(ConversationMember.objects.filter(conversation_id=group).values_list("user_id", flat=True))
        self.assertEqual(ids, {self.b.id, self.c.id})
        res = self.api(self.b).post(f"/api/chat/groups/{group}/add-member/", {"user_id": self.a.id})
        self.assertEqual(res.status_code, 403)

    def test_old_endpoints_share_the_same_block(self):
        conv = self.private(self.a, self.b)
        base = f"/api/chat/conversations/{conv}/private/{self.b.id}"
        self.assertEqual(self.api(self.a).post(f"{base}/block/").status_code, 200)
        self.assertTrue(UserBlock.objects.filter(blocker=self.a, blocked=self.b).exists())
        self.assertEqual(self.api(self.a).post(f"{base}/unblock/").status_code, 200)
        self.assertFalse(UserBlock.objects.exists())

    def test_mutual_block(self):
        conv = self.private(self.a, self.b)
        self.block(self.a, self.b)
        self.block(self.b, self.a)
        self.api(self.a).delete(f"/api/chat/blocks/{self.b.id}/")
        self.assertEqual(self.send(self.a, conv).status_code, 403)
        self.assertEqual(self.send(self.b, conv).status_code, 403)

    def test_blocking_ends_active_call(self):
        conv = self.private(self.a, self.b)
        call = CallSession.objects.create(
            conversation_id=conv, caller=self.b, receiver=self.a, call_type="audio")
        for u in (self.a, self.b):
            CallParticipant.objects.create(call=call, user=u, status=CallParticipant.RINGING)
        self.assertEqual(self.block(self.a, self.b).status_code, 200)
        call.refresh_from_db()
        self.assertEqual(call.status, CallSession.ENDED)


class SocketTests(Base):
    async def connect(self, consumer, user, **kwargs):
        ws = WebsocketCommunicator(consumer.as_asgi(), "/ws/")
        ws.scope.update(user=user, url_route={"kwargs": kwargs})
        ok, _ = await ws.connect()
        self.assertTrue(ok)
        return ws

    async def until(self, ws, event):
        while True:
            data = await ws.receive_json_from()
            if event in (data.get("type"), data.get("action")):
                return data

    def test_sockets(self):
        conv = self.private(self.a, self.b)
        async_to_sync(self._sockets)(conv)

    async def _sockets(self, conv):
        old = await self.connect(ChatConsumer, self.b, conversation_id=conv)
        new = await self.connect(RealtimeConsumer, self.b)
        await self.until(new, "presence_state")

        await old.send_json_to({"action": "send_message", "text": "hi"})
        got = await self.until(old, "new_message")
        self.assertEqual(got["message"]["sender"]["phone"], "••••2222")
        await new.send_json_to({"event": "send_message", "conversation_id": conv, "text": "yo"})
        got = await self.until(new, "message_ack")
        self.assertEqual(got["data"]["message"]["sender"]["phone"], "••••2222")

        await database_sync_to_async(self.api(self.a).post)(
            "/api/chat/blocks/", {"user_id": self.b.id}, format="json")
        count = await Message.objects.acount()
        await old.send_json_to({"action": "send_message", "text": "blocked"})
        await self.until(old, "error")
        for frame in (
            {"event": "send_message", "conversation_id": conv, "text": "blocked"},
            {"event": "call_offer", "target_user": self.a.id, "payload": {}},
        ):
            await new.send_json_to(frame)
            await self.until(new, "error")
        self.assertEqual(await Message.objects.acount(), count)
        await new.send_json_to({"event": "presence_query", "user_ids": [self.a.id]})
        self.assertEqual((await self.until(new, "presence_state"))["data"]["users"], [])

        # Deleting the account closes its open socket.
        await database_sync_to_async(self.api(self.b).delete)(
            "/api/accounts/delete/", {"phone": B}, format="json")
        await self.until(new, "account_deleted")
        self.assertEqual((await new.receive_output())["type"], "websocket.close")
        await old.disconnect()


class DeleteAccountTests(Base):
    def delete(self, user, phone):
        return self.api(user).delete("/api/accounts/delete/", {"phone": phone}, format="json")

    def test_needs_own_number(self):
        for wrong in ("", "1111", B):
            self.assertEqual(self.delete(self.a, wrong).status_code, 400)
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active)

    def test_delete(self):
        conv, group = self.private(self.a, self.b), self.group(self.a, self.b, self.c)
        solo = self.group(self.a)
        self.send(self.a, conv, "keep me")
        self.send(self.a, group, "keep me too")
        self.a.profile_picture.save("p.jpg", ContentFile(b"x"))
        storage, name = self.a.profile_picture.storage, self.a.profile_picture.name
        UserFCMToken.objects.create(user=self.a, token="t")
        api, refresh = self.api(self.a), str(RefreshToken.for_user(self.a))

        self.assertEqual(self.delete(self.a, A).status_code, 200)

        # Tokens are dead.
        self.assertEqual(api.get("/api/accounts/me/").status_code, 401)
        self.assertEqual(
            APIClient().post("/api/token/refresh/", {"refresh": refresh}).status_code, 401)

        # Personal data is gone.
        self.assertFalse(storage.exists(name))
        self.assertFalse(UserFCMToken.objects.exists())
        self.assertFalse(Conversation.objects.filter(id=solo).exists())
        bob = self.api(self.b)
        data = bob.get("/api/chat/conversations/").data
        text = json.dumps(data, default=str)
        self.assertNotIn("Asha", text)
        self.assertNotIn("1111", text)
        self.assertEqual(bob.get("/api/chat/search-user/", {"phone": A}).status_code, 404)

        # Other people keep their history; the group has a new admin.
        msgs = bob.get(f"/api/chat/conversations/{conv}/messages/").data
        self.assertEqual(msgs[0]["text"], "keep me")
        self.assertEqual(msgs[0]["sender"]["full_name"], "Deleted account")
        self.assertTrue(msgs[0]["sender"]["is_deleted"])
        self.assertFalse(ConversationMember.objects.filter(conversation_id=group, user=self.a).exists())
        self.assertTrue(ConversationMember.objects.get(conversation_id=group, user=self.b).is_admin)
        self.assertEqual(self.send(self.b, conv).status_code, 403)
        self.assertGreaterEqual(
            bob.post("/api/chat/calls/start/", {"conversation_id": conv}).status_code, 400)

        # The number can register again as a brand new person.
        again = User.objects.create_user(A, "New")
        self.assertNotEqual(again.id, self.a.id)
        self.assertEqual(self.api(again).get("/api/chat/conversations/").data, [])


class ReportTests(Base):
    def report(self, user, **data):
        return self.api(user).post("/api/chat/reports/", data, format="json")

    def test_report_user(self):
        self.assertEqual(self.report(self.a, user_id=self.b.id, reason="spam").status_code, 201)
        again = self.report(self.a, user_id=self.b.id, reason="scam")
        self.assertEqual((again.status_code, again.data["already_reported"]), (200, True))
        self.assertEqual(Report.objects.count(), 1)

    def test_report_message_keeps_the_text(self):
        conv = self.private(self.a, self.b)
        msg = self.send(self.b, conv, "nasty").data["id"]
        self.assertEqual(self.report(self.c, message_id=msg, reason="hate").status_code, 404)
        self.assertEqual(self.report(self.b, message_id=msg, reason="hate").status_code, 400)
        self.assertEqual(self.report(self.a, message_id=msg, reason="hate").status_code, 201)
        self.api(self.b).delete(f"/api/chat/messages/{msg}/delete/")
        report = Report.objects.get()
        self.assertEqual((report.reported_user, report.message_text), (self.b, "nasty"))

    def test_invalid(self):
        for data, code in (
            ({"user_id": self.b.id, "reason": "nope"}, 400),
            ({"user_id": self.b.id}, 400),
            ({"user_id": self.a.id, "reason": "spam"}, 400),
            ({"user_id": 9999, "reason": "spam"}, 404),
            ({"reason": "spam"}, 404),
            ({"message_id": "abc", "reason": "spam"}, 404),
        ):
            self.assertEqual(self.report(self.a, **data).status_code, code, data)

    def test_admin_pages(self):
        self.report(self.a, user_id=self.b.id, reason="spam")
        boss = User.objects.create_superuser("+9779844444444")
        self.client.force_login(boss)
        url = "/admin/chats/report/"
        self.assertContains(self.client.get(url), "Bina")
        self.assertEqual(self.client.get(f"{url}{Report.objects.get().id}/change/").status_code, 200)
