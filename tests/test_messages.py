import unittest
from unittest.mock import Mock

from sdo_reborn.client import SDOClient, SDOError


class MessageTests(unittest.TestCase):
    def setUp(self):
        self.client = SDOClient()
        self.client._message_context = Mock(return_value=("page", 42))

    def test_self_conversation_appears_when_regular_list_is_empty(self):
        self.client._ajax = Mock(side_effect=[{"conversations": []}, {"id": 7, "name": ""}])
        self.assertEqual(self.client.conversations(), [{"id": 7, "name": "Сообщения себе", "unread": 0}])

    def test_direct_conversation_includes_other_user_id_and_safe_avatar(self):
        self.client._ajax = Mock(side_effect=[
            {"conversations": [
                {"id": 11, "name": "Иван Петров", "type": 1, "unreadcount": 2,
                 "members": [{"id": 42}, {"id": 99, "profileimageurl": "https://sdo.i-spo.ru/pluginfile.php/99/user/icon/boost/f1"}]},
                {"id": 12, "name": "Группа", "type": 2, "unreadcount": 0,
                 "imageurl": "https://evil.invalid/pluginfile.php/1/user/icon/f1",
                 "members": [{"id": 42}, {"id": 100}]},
            ]},
            None,
        ])
        self.assertEqual(self.client.conversations(), [
            {"id": 11, "name": "Иван Петров", "unread": 2, "userId": 99,
             "avatar": "https://sdo.i-spo.ru/pluginfile.php/99/user/icon/boost/f1"},
            {"id": 12, "name": "Группа", "unread": 0},
        ])

    def test_search_people_returns_safe_avatar_only(self):
        self.client._ajax = Mock(return_value={
            "contacts": [{
                "id": 51, "fullname": "Ксения Иванова", "canmessage": True,
                "profileimageurl": "https://sdo.i-spo.ru/pluginfile.php/51/user/icon/boost/f2?rev=3",
                "conversations": [{"id": 20, "type": 1}],
            }],
            "noncontacts": [{
                "id": 52, "fullname": "Ксения Петрова", "canmessage": False,
                "profileimageurl": "https://evil.invalid/avatar.png",
                "conversations": [],
            }],
        })
        self.assertEqual(self.client.search_people("Ксения"), [
            {"userId": 51, "id": 20, "name": "Ксения Иванова", "canMessage": True, "isContact": True,
             "avatar": "https://sdo.i-spo.ru/pluginfile.php/51/user/icon/boost/f2?rev=3"},
            {"userId": 52, "id": None, "name": "Ксения Петрова", "canMessage": False, "isContact": False,
             "avatar": ""},
        ])

    def test_send_requires_server_confirmation(self):
        self.client._ajax = Mock(return_value=None)
        with self.assertRaises(SDOError):
            self.client.send_message(7, "Привет")
        self.client._ajax.assert_called_once_with(
            "page", "core_message_send_messages_to_conversation",
            {"conversationid": 7, "messages": [{"text": "Привет", "textformat": 0}]},
        )

    def test_profile_uses_logged_in_users_name_and_picture(self):
        profile = self.client.profile('<div class="usermenu"><span class="usertext">Иван Иванов</span><img class="userpicture" src="/avatar.png"></div>')
        self.assertEqual(profile, {"name": "Иван Иванов", "avatar": "https://sdo.i-spo.ru/avatar.png"})
