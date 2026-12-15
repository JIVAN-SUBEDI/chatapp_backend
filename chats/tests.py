import io
import json
import tempfile
import time
from unittest.mock import patch

import httpx
import jwt
from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import OperationalError, connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.phones import country_code

from .consumers import ChatConsumer
from . import apns
from . import call_service as cs
from .firebase import send_call_update_push, send_incoming_call_push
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

    def test_country_code_is_optional_at_home(self):
        indian = User.objects.create_user("+919811111111", "Ira")   # A's digits
        american = User.objects.create_user("+14155550123", "Amy")

        def find(me, typed):
            return self.api(me).get("/api/chat/search-user/", {"phone": typed}).data.get("id")

        for typed in ("9811111111", "981-111 1111", "09811111111", A, A[1:], "009779811111111"):
            self.assertEqual(find(self.b, typed), self.a.id, typed)
        # The same digits mean someone else in India.
        other = User.objects.create_user("+919899999999", "Om")
        self.assertEqual(find(other, "9811111111"), indian.id)
        self.assertEqual(find(other, A), self.a.id)
        self.assertEqual(find(self.b, "+919811111111"), indian.id)
        # Abroad without its code, a wrong code, or part of a number: nobody.
        for typed in ("4155550123", "+919822222222", "11111111", "1111", "+", "abc"):
            self.assertIsNone(find(self.b, typed), typed)
        self.assertEqual(find(self.b, "+14155550123"), american.id)

        res = self.api(self.b).post(
            "/api/chat/private/start/", {"phone": "9811111111"}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertIn(self.a.id, [m["user"]["id"] for m in res.data["members"]])

    def test_country_code(self):
        for phone, code in ((A, "977"), ("+919811111111", "91"), ("+14155550123", "1"),
                            ("+79161234567", "7"), ("+447911123456", "44"),
                            ("+971501234567", "971"), ("deleted-4", ""), ("", "")):
            self.assertEqual(country_code(phone), code)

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


    def test_read_message_means_read_up_to_it(self):
        conv = self.private(self.a, self.b)
        Message.objects.bulk_create(
            [Message(conversation_id=conv, sender=self.a, text=str(i)) for i in range(700)])
        ids = list(Message.objects.order_by("id").values_list("id", flat=True))
        # Same time on every message: only the id says what came before.
        Message.objects.update(created_at=Message.objects.get(pk=ids[0]).created_at)
        async_to_sync(self._read)(conv, ids[650])
        unread = Message.objects.exclude(read_by=self.b).values_list("id", flat=True)
        self.assertEqual(list(unread), ids[651:])

        old = self.private(self.a, self.c)
        self.send(self.a, old)
        last = self.send(self.a, old).data["id"]
        async_to_sync(self._read_old)(old, last)
        self.assertFalse(Message.objects.filter(conversation_id=old).exclude(read_by=self.c).exists())

    async def _read(self, conv, message_id):
        ws = await self.connect(RealtimeConsumer, self.b)
        other = await self.connect(RealtimeConsumer, self.b)
        await ws.send_json_to(
            {"event": "read_message", "conversation_id": conv, "message_id": message_id})
        got = await self.until(other, "message_read")   # my other phone clears its badge
        self.assertEqual(got["data"]["message_id"], message_id)
        await ws.disconnect()
        await other.disconnect()

    async def _read_old(self, conv, message_id):
        ws = await self.connect(ChatConsumer, self.c, conversation_id=conv)
        await ws.send_json_to({"action": "read_message", "message_id": message_id})
        await self.until(ws, "read_message")
        await ws.disconnect()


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


class IncomingCallPushTests(SimpleTestCase):
    def test_android_is_data_only_and_ios_gets_a_banner(self):
        call = {"call_id": 7, "conversation_id": 3, "caller_id": 1,
                "caller_name": "Asha", "call_type": "video", "is_video_call": True}
        with patch("builtins.print"), patch("chats.firebase.init_firebase"), \
                patch("chats.firebase.messaging.send", return_value="id") as send:
            self.assertEqual(send_incoming_call_push(token="t", call_data=call), "id")

        # What really goes over the wire to FCM.
        sent = json.loads(str(send.call_args.args[0]))
        self.assertNotIn("notification", sent)
        self.assertEqual(sent["android"], {"priority": "high", "ttl": "45s"})
        self.assertEqual(sent["data"], {
            "type": "incoming_call", "call_id": "7", "call_uuid": "",
            "conversation_id": "3", "caller_id": "1", "caller_name": "Asha",
            "caller_avatar": "", "conversation_name": "", "call_type": "video",
            "is_video_call": "true", "is_video": "true", "is_group": "false", "avatar": "",
        })
        headers = sent["apns"]["headers"]
        self.assertEqual((headers["apns-priority"], headers["apns-push-type"]), ("10", "alert"))
        self.assertAlmostEqual(int(headers["apns-expiration"]), time.time() + 45, delta=5)
        self.assertEqual(sent["apns"]["payload"]["aps"], {
            "alert": {"title": "Incoming call", "body": "Asha is calling you…"},
            "sound": "default",
        })


REAL_CLIENT = httpx.Client
V1, V2 = "a1" * 32, "b2" * 32


class PushTokenTests(Base):
    def save(self, user, **data):
        res = self.api(user).post("/api/chat/fcm-token/", data, format="json")
        self.assertEqual(res.status_code, 200, res.data)

    def rows(self):
        return sorted(
            UserFCMToken.objects.values_list("user__full_name", "token", "voip_token"), key=str)

    def test_paired_in_either_order(self):
        self.save(self.a, token="f1", platform="ios", device_id="A")
        self.save(self.a, voip_token=V1.upper(), platform="ios")
        self.save(self.b, voip_token=V2, platform="ios")
        self.save(self.b, token="f2", platform="ios", device_id="B")
        self.assertEqual(self.rows(), [("Asha", "f1", V1), ("Bina", "f2", V2)])
        # App start posts both again: nothing changes.
        self.save(self.a, voip_token=V1, platform="ios")
        self.save(self.a, token="f1", platform="ios", device_id="A")
        self.assertEqual(self.rows(), [("Asha", "f1", V1), ("Bina", "f2", V2)])

    def test_never_paired_with_android(self):
        self.save(self.a, token="droid", platform="android", device_id="X")
        self.save(self.a, voip_token=V1, platform="ios")
        self.assertEqual(self.rows(), [("Asha", "droid", None), ("Asha", None, V1)])

    def test_new_fcm_token_on_same_iphone_keeps_voip(self):
        self.save(self.a, token="f1", platform="ios", device_id="A")
        self.save(self.a, voip_token=V1, platform="ios")
        self.save(self.a, token="f2", platform="ios", device_id="A")
        self.assertEqual(self.rows(), [("Asha", "f1", None), ("Asha", "f2", V1)])

    def test_two_iphones(self):
        self.save(self.a, token="f1", platform="ios", device_id="A")
        self.save(self.a, voip_token=V1, platform="ios")
        self.save(self.a, token="f2", platform="ios", device_id="B")
        self.save(self.a, voip_token=V2, platform="ios")
        self.save(self.a, voip_token=V1, platform="ios")
        self.assertEqual(self.rows(), [("Asha", "f1", V1), ("Asha", "f2", V2)])

    def test_other_user_logs_in_on_the_phone(self):
        self.save(self.a, token="f1", platform="ios", device_id="A")
        self.save(self.a, voip_token=V1, platform="ios")
        self.save(self.b, token="f2", platform="ios", device_id="A")
        self.assertEqual(self.rows(), [("Asha", "f1", None), ("Bina", "f2", None)])
        self.save(self.b, voip_token=V1, platform="ios")
        self.assertEqual(self.rows(), [("Asha", "f1", None), ("Bina", "f2", V1)])

    def test_voip_token_moves_to_a_user_without_devices(self):
        self.save(self.a, token="f1", platform="ios", device_id="A")
        self.save(self.a, voip_token=V1, platform="ios")
        self.save(self.b, voip_token=V1, platform="ios")
        self.assertEqual(self.rows(), [("Asha", "f1", None), ("Bina", None, V1)])

    def test_logout_and_validation(self):
        self.save(self.a, token="f1", platform="ios", device_id="A")
        self.save(self.a, voip_token=V1, platform="ios")
        url = "/api/chat/fcm-token/"
        self.api(self.b).delete(url, {"voip_token": V1}, format="json")
        self.assertEqual(len(self.rows()), 1)
        self.api(self.a).delete(url, {"voip_token": V1}, format="json")
        self.assertEqual(self.rows(), [])
        for bad in ({}, {"voip_token": "../x"}, {"voip_token": "zz" * 32}):
            self.assertEqual(self.api(self.a).post(url, bad, format="json").status_code, 400)


class VoipPushTests(Base):
    CALL = {"call_id": 7, "conversation_id": 3, "caller_name": "Asha",
            "is_video_call": True, "is_group_call": False}

    def setUp(self):
        super().setUp()
        key = ec.generate_private_key(ec.SECP256R1())
        self.public = key.public_key()
        with tempfile.NamedTemporaryFile(suffix=".p8", delete=False) as f:
            f.write(key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()))
        for p in (override_settings(APNS_KEY_PATH=f.name),
                  patch("chats.apns.httpx.Client", self.client_factory),
                  patch("builtins.print")):
            p.enable() if hasattr(p, "enable") else p.start()
            self.addCleanup(p.disable if hasattr(p, "disable") else p.stop)
        self.fcm = patch("chats.firebase.send_incoming_call_push").start()
        self.addCleanup(patch.stopall)
        apns._forget_provider_token()
        self.requests, self.answers = [], {}
        UserFCMToken.objects.create(user=self.b, token="f1", voip_token=V1, platform="ios")

    def client_factory(self, **kwargs):
        self.assertTrue(kwargs.pop("http2"))

        def apple(request):
            self.requests.append(request)
            status, reason = self.answers.get(request.url.host, (200, ""))
            return httpx.Response(status, json={"reason": reason} if reason else None)
        return REAL_CLIENT(transport=httpx.MockTransport(apple), **kwargs)

    def test_request_matches_the_spec(self):
        with self.assertNoLogs("chats.apns", "ERROR"):
            cs.push_incoming([self.b.id], self.CALL)
        request, = self.requests
        self.assertEqual(str(request.url), f"https://api.push.apple.com/3/device/{V1}")
        h = request.headers
        self.assertEqual(
            (h["apns-topic"], h["apns-push-type"], h["apns-priority"], h["apns-expiration"]),
            ("com.johnworkspace.hiddenly.voip", "voip", "10", "0"))
        token = h["authorization"].removeprefix("bearer ")
        self.assertEqual(jwt.get_unverified_header(token)["kid"], "UP862PDRX8")
        self.assertEqual(
            jwt.decode(token, self.public, algorithms=["ES256"])["iss"], "S63RJ2SBPM")
        self.assertEqual(json.loads(request.content), {
            "type": "call_invite", "call_id": "7", "conversation_id": "3",
            "caller_name": "Asha", "title": "Asha", "is_video": True,
            "is_group": False, "avatar": "",
        })
        self.fcm.assert_not_called()          # no banner on top of the ring
        cs.push_incoming([self.b.id], self.CALL)
        self.assertEqual(self.requests[1].headers["authorization"], h["authorization"])

    def test_group_title(self):
        cs.push_incoming([self.b.id], {
            **self.CALL, "is_group_call": True, "conversation_name": "Family"})
        body = json.loads(self.requests[0].content)
        self.assertEqual((body["title"], body["caller_name"], body["is_group"]),
                         ("Family", "Asha", True))

    def test_development_build_uses_sandbox(self):
        for answer in ((400, "BadDeviceToken"), (403, "BadDeviceToken"),
                       (403, "BadEnvironmentKeyInToken")):
            with self.subTest(answer):
                self.requests.clear()
                self.answers["api.push.apple.com"] = answer
                cs.push_incoming([self.b.id], self.CALL)
                first, second = self.requests
                self.assertEqual(second.url.host, "api.sandbox.push.apple.com")
                self.assertEqual(second.url.path, first.url.path)
                self.assertEqual(second.content, first.content)
                for h in ("authorization", "apns-topic", "apns-push-type",
                          "apns-priority", "apns-expiration"):
                    self.assertEqual(second.headers[h], first.headers[h])
                self.fcm.assert_not_called()
                self.assertTrue(UserFCMToken.objects.filter(voip_token=V1).exists())

    def test_both_servers_refuse_sends_banner(self):
        # A refused key must not delete a good token; a token both call bad goes.
        for production, kept in (((403, "InvalidProviderToken"), V1),
                                 ((400, "BadDeviceToken"), None)):
            with self.subTest(production):
                self.requests.clear()
                self.fcm.reset_mock()
                self.answers["api.push.apple.com"] = production
                self.answers["api.sandbox.push.apple.com"] = (400, "BadDeviceToken")
                with self.assertLogs("chats.apns", "ERROR"):
                    cs.push_incoming([self.b.id], self.CALL)
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.fcm.call_args.kwargs["token"], "f1")
                self.assertEqual(UserFCMToken.objects.get().voip_token, kept)

    def test_dead_token_is_deleted_and_banner_used(self):
        self.answers["api.push.apple.com"] = (410, "Unregistered")
        with self.assertLogs("chats.apns", "ERROR"):
            cs.push_incoming([self.b.id], self.CALL)
        self.assertEqual(UserFCMToken.objects.get().voip_token, None)
        self.assertEqual(self.fcm.call_args.kwargs["token"], "f1")

    def test_missing_key_or_wrong_topic_falls_back_but_keeps_token(self):
        with self.assertLogs("chats.apns", "ERROR"), \
                override_settings(APNS_KEY_PATH="missing.p8"):
            cs.push_incoming([self.b.id], self.CALL)
        self.answers["api.push.apple.com"] = (400, "DeviceTokenNotForTopic")
        with self.assertLogs("chats.apns", "ERROR"):
            cs.push_incoming([self.b.id], self.CALL)
        self.assertEqual(self.fcm.call_count, 2)
        self.assertEqual(UserFCMToken.objects.get().voip_token, V1)

    def test_other_devices_still_use_fcm(self):
        UserFCMToken.objects.create(user=self.b, token="droid", platform="android")
        UserFCMToken.objects.create(user=self.b, token="old-ios", platform="ios")
        cs.push_incoming([self.b.id], self.CALL)
        self.assertEqual({c.kwargs["token"] for c in self.fcm.call_args_list}, {"droid", "old-ios"})

    def test_call_over_reaches_iphone_in_background(self):
        with patch("chats.firebase.init_firebase"), \
                patch("chats.firebase.messaging.send") as send:
            send_call_update_push(token="f1", data={"type": "call_missed", "call_id": 7})
        sent = json.loads(str(send.call_args.args[0]))
        self.assertEqual(sent["data"], {"type": "call_missed", "call_id": "7"})
        self.assertNotIn("notification", sent)
        self.assertEqual(sent["apns"]["payload"]["aps"], {"content-available": 1})


class PushFailureTests(Base):
    """A push problem is logged; calls and messages keep working."""

    def setUp(self):
        super().setUp()
        self.conv = self.private(self.a, self.b)
        self.device = UserFCMToken.objects.create(
            user=self.b, token="f1", voip_token=V1, platform="ios", is_active=True)

    def call_and_message(self):
        with patch("builtins.print"):
            start = self.api(self.a).post(
                "/api/chat/calls/start/", {"conversation_id": self.conv}, format="json")
            self.assertEqual(start.status_code, 201, start.data)
            url = f"/api/chat/calls/{CallSession.objects.latest('id').id}/status/"
            for user, action in ((self.b, "accept"), (self.a, "ended")):
                res = self.api(user).post(url, {"action": action}, format="json")
                self.assertEqual(res.status_code, 200, res.data)
            self.assertEqual(self.send(self.a, self.conv).status_code, 201)
        return start.data["push_sent"]

    def test_push_table_not_migrated(self):
        error = OperationalError("no such column: voip_token")
        with patch.object(UserFCMToken, "objects") as objects, self.assertLogs("chats", "ERROR"):
            objects.filter.side_effect = error
            self.assertEqual(self.call_and_message(), 0)

    def test_everything_crashes(self):
        boom = RuntimeError("boom")
        with patch("chats.apns.send_voip_push", side_effect=boom), \
                patch("chats.firebase.send_incoming_call_push", side_effect=boom), \
                patch("chats.firebase.send_call_update_push", side_effect=boom), \
                patch("chats.firebase.send_message_push", side_effect=boom), \
                self.assertLogs("chats", "ERROR"):
            self.assertEqual(self.call_and_message(), 0)
        self.device.refresh_from_db()
        self.assertTrue(self.device.is_active)      # not the device's fault

    def test_voip_module_missing_still_sends_banner(self):
        with patch.dict("sys.modules", {"chats.apns": None}), \
                patch("chats.firebase.send_incoming_call_push", return_value="id") as banner, \
                patch("chats.firebase.send_call_update_push"), \
                patch("chats.firebase.send_message_push"), \
                self.assertLogs("chats", "ERROR"):
            self.assertEqual(self.call_and_message(), 1)
        banner.assert_called_once()


class ChatListTests(Base):
    def row(self, user, conv):
        rows = self.api(user).get("/api/chat/conversations/").data
        return next(r for r in rows if r["id"] == conv)

    def unread(self, user, conv):
        return self.row(user, conv)["unread_count"]

    def react(self, user, conv, message_id):
        return self.api(user).post(f"/api/chat/conversations/{conv}/send/", {
            "message_type": "reaction", "reaction": "\U0001F44D", "reaction_to": message_id,
        }, format="json")

    def test_react_without_socket(self):
        conv, other = self.private(self.a, self.b), self.private(self.a, self.c)
        target = self.send(self.a, conv, "hello").data["id"]
        secret = self.send(self.a, other, "secret").data["id"]
        UserFCMToken.objects.create(user=self.a, token="f1", platform="android")
        with patch("chats.views.notify_conversation") as notify, \
                patch("chats.firebase.send_message_push") as push:
            res = self.react(self.b, conv, target)
        self.assertEqual(res.status_code, 201, res.data)
        for data in (res.data, notify.call_args.args[2]):
            self.assertEqual(
                (data["message_type"], data["reaction"], data["reaction_to"]),
                ("reaction", "\U0001F44D", target))
        self.assertEqual(push.call_args.kwargs["message_data"]["body"],
                         "Reacted \U0001F44D to a message")

        # A message from a chat I'm not in, a deleted one, or nonsense.
        self.delete(self.a, target)
        for bad in (secret, target, 999999, "abc"):
            res = self.react(self.b, conv, bad)
            self.assertEqual(res.status_code, 404, bad)
            self.assertNotIn("secret", str(res.data))
        self.assertEqual(self.react(self.b, conv, None).status_code, 400)
        self.assertEqual(self.send(self.b, conv, "").status_code, 400)

    def delete(self, user, message_id):
        res = self.api(user).delete(f"/api/chat/messages/{message_id}/delete/")
        self.assertEqual(res.status_code, 200)

    def test_preview(self):
        conv = self.private(self.a, self.b)
        self.assertIsNone(self.row(self.b, conv)["last_message"])
        one = self.send(self.a, conv, "one").data["id"]
        two = self.send(self.a, conv, "two").data["id"]
        self.react(self.b, conv, two)
        self.assertEqual(self.row(self.b, conv)["last_message"]["text"], "two")
        self.delete(self.a, two)
        self.assertEqual(self.row(self.b, conv)["last_message"]["text"], "one")
        self.delete(self.a, one)
        last = self.row(self.b, conv)["last_message"]
        self.assertEqual((last["id"], last["is_deleted"], last["text"]), (two, True, ""))

    def test_unread_count(self):
        conv, other = self.private(self.a, self.b), self.private(self.c, self.b)
        ids = [self.send(self.a, conv, str(i)).data["id"] for i in range(5)]
        self.send(self.c, other)
        self.assertEqual((self.unread(self.b, conv), self.unread(self.b, other)), (5, 1))
        self.assertEqual(self.unread(self.a, conv), 0)          # own messages

        self.delete(self.a, ids[4])
        self.assertEqual(self.unread(self.b, conv), 4)
        self.api(self.b).post(f"/api/chat/messages/{ids[1]}/read/")
        self.assertEqual(self.unread(self.b, conv), 2)
        self.api(self.b).post(f"/api/chat/conversations/{conv}/read/")
        self.assertEqual(self.unread(self.b, conv), 0)
        self.react(self.a, conv, ids[0])
        self.assertEqual(self.unread(self.b, conv), 0)          # reactions
        self.assertEqual(self.unread(self.b, other), 1)

        self.send(self.a, conv)
        started = self.api(self.b).post(
            "/api/chat/private/start/", {"user_id": self.a.id}, format="json")
        self.assertEqual((started.status_code, started.data["unread_count"]), (200, 1))
        self.send(self.b, conv)                                 # replying = read
        self.assertEqual(self.unread(self.b, conv), 0)

    def test_old_gaps_dont_leave_a_badge(self):
        # Older app builds marked only the one message they were told about.
        conv = self.private(self.a, self.b)
        last = [self.send(self.a, conv).data["id"] for _ in range(3)][-1]
        Message.objects.get(pk=last).read_by.add(self.b)
        self.assertEqual(self.unread(self.b, conv), 0)

    def test_new_group_member_starts_at_zero(self):
        group = self.group(self.a, self.b)
        self.send(self.a, group)
        res = self.api(self.a).post(
            f"/api/chat/groups/{group}/add-member/", {"user_id": self.c.id}, format="json")
        self.assertIn(res.status_code, (200, 201), res)
        self.assertEqual((self.unread(self.b, group), self.unread(self.c, group)), (1, 0))
        self.send(self.a, group)
        self.assertEqual((self.unread(self.b, group), self.unread(self.c, group)), (2, 1))

    def test_count_is_never_broadcast(self):
        with patch("chats.views.notify_users") as users, \
                patch("chats.views.notify_conversation") as members:
            group = self.group(self.a, self.b)
            self.api(self.a).patch(
                f"/api/chat/groups/{group}/update/", {"name": "New"}, format="json")
            self.private(self.a, self.b)
        calls = users.call_args_list + members.call_args_list
        self.assertGreaterEqual(len(calls), 3)
        self.assertNotIn("unread_count", str(calls))


class CheckDataTests(Base):
    def run_check(self):
        out = io.StringIO()
        call_command("check_data", stdout=out, no_color=True)
        return out.getvalue()

    def test_finds_what_postgres_refuses(self):
        self.assertIn("No problems found", self.run_check())
        if connection.vendor != "sqlite":
            return
        bad = Message.objects.create(
            conversation_id=self.private(self.a, self.b), sender=self.a,
            text="a\x00b", reaction="x" * 31)
        out = self.run_check()
        self.assertIn(f"reaction longer than 30, ids [{bad.id}]", out)
        self.assertIn(f"text has a NUL character, ids [{bad.id}]", out)
        self.assertIn("2 problem(s)", out)

    def test_dump_and_load_keep_ids_and_read_marks(self):
        conv = self.private(self.a, self.b)
        sent = self.send(self.a, conv).data["id"]
        self.api(self.b).post(f"/api/chat/messages/{sent}/read/")
        before = self.run_check()
        stamp = Message.objects.get(pk=sent).updated_at
        path = tempfile.mkdtemp() + "/data.json"
        call_command("dumpdata", exclude=[
            "contenttypes", "auth.permission", "admin", "sessions"], output=path, verbosity=0)
        call_command("flush", interactive=False, verbosity=0)
        self.assertEqual(User.objects.count(), 0)
        call_command("loaddata", path, verbosity=0)
        self.assertEqual(self.run_check(), before)
        message = Message.objects.get(pk=sent)
        self.assertEqual(message.sender_id, self.a.id)
        self.assertLess(abs((message.updated_at - stamp).total_seconds()), 0.002)
        self.assertTrue(message.read_by.filter(pk=self.b.pk).exists())
        self.assertEqual(self.send(self.a, conv).status_code, 201)


class MessagePushTests(Base):
    def test_iphone_banner_can_show_the_photo(self):
        self.a.profile_picture.save("me.jpg", ContentFile(b"x"))
        conv = self.private(self.a, self.b)
        UserFCMToken.objects.create(user=self.b, token="f1", platform="ios")
        with patch("builtins.print"), patch("chats.firebase.init_firebase"), \
                patch("chats.firebase.messaging.send", return_value="id") as send:
            self.send(self.a, conv)
        sent = json.loads(str(send.call_args.args[0]))
        self.assertEqual(sent["apns"]["payload"]["aps"]["mutable-content"], 1)
        self.assertNotIn("notification", sent)
        avatar = sent["data"]["sender_avatar"]
        self.assertTrue(avatar.startswith("https://hiddenly.org/media/profiles/"), avatar)
        self.assertTrue(avatar.endswith(".jpg"))

        # Over the socket too, where there is no request to build the address.
        message = Message.objects.create(conversation_id=conv, sender=self.a, text="yo")
        with patch("chats.firebase.send_message_push") as push:
            from .realtime import push_new_message
            push_new_message(message, self.a)
        self.assertEqual(push.call_args.kwargs["message_data"]["sender_avatar"], avatar)

        self.b.profile_picture = None
        self.b.save()
        with patch("chats.firebase.send_message_push") as push:
            push_new_message(Message.objects.create(
                conversation_id=conv, sender=self.b, text="x"), self.b)
        self.assertEqual(push.call_args, None)       # A has no device
        UserFCMToken.objects.create(user=self.a, token="f2", platform="ios")
        with patch("chats.firebase.send_message_push") as push:
            push_new_message(Message.objects.create(
                conversation_id=conv, sender=self.b, text="x"), self.b)
        self.assertEqual(push.call_args.kwargs["message_data"]["sender_avatar"], "")

    def test_socket_buffer(self):
        from backend import settings  # the real one: tests swap in a memory layer
        self.assertEqual(settings.CHANNEL_LAYERS["default"]["CONFIG"]["capacity"], 1500)


class InviteLinkTests(SimpleTestCase):
    def test_app_ownership_files(self):
        for url, key in (("/.well-known/apple-app-site-association", "applinks"),
                         ("/.well-known/assetlinks.json", None)):
            res = self.client.get(url, secure=True)
            self.assertEqual((res.status_code, res["Content-Type"]), (200, "application/json"), url)
            data = res.json()
            if key:
                self.assertEqual(data[key]["details"][0]["appID"],
                                 "S63RJ2SBPM.com.johnworkspace.hiddenly")
            else:
                self.assertEqual(len(data[0]["target"]["sha256_cert_fingerprints"]), 2)

    def test_pages(self):
        res = self.client.get("/u/", {"id": "5", "n": '<b>Asha</b> "x"'}, secure=True)
        html = res.content.decode()
        self.assertEqual(res.status_code, 200)
        self.assertIn("&lt;b&gt;Asha&lt;/b&gt; &quot;x&quot; wants to chat with you", html)
        self.assertNotIn("<b>Asha", html)
        self.assertIn('content="https://testserver/links/share.png"', html)
        self.assertIn("hiddenly://", html)
        home = self.client.get("/")
        self.assertContains(home, "Stay <span class=\"accent\">hidden</span>")
        self.assertContains(home, "••••8204")
        self.assertNotContains(home, "Chat Backend Test")
        res = self.client.get("/invite/")
        self.assertContains(res, "Join me on Hiddenly")
        self.assertContains(res, "apps.apple.com/app/id6846156646")

    def test_assets(self):
        for name, kind in (("icon.png", "image/png"), ("hero.webp", "image/webp"),
                           ("PlusJakartaSans-ExtraBold.ttf", "font/ttf")):
            res = self.client.get(f"/links/{name}")
            self.assertEqual((res.status_code, res["Content-Type"]), (200, kind))
            res.close()
        for bad in ("..%2Fsettings.py", "nope.png", "%2E%2E%2F%2E%2E%2Fmanage.py"):
            self.assertEqual(self.client.get(f"/links/{bad}").status_code, 404, bad)
