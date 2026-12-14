"""The clients' Telegram bot: /start with a client key subscribes the chat (stored as 'client:<id>'), alerts go out through the
clients' bot token, expired clients are told so and get nothing, and a reminder comes before the end."""
import asyncio, json, os, tempfile, time, unittest
import httpx
from tests.helpers import cfg
from narrative_alerts.clients import key_hash, new_key
from narrative_alerts.db import DB
from narrative_alerts.notify import Notifier, as_command, handle_command, remind_expiring


class FakeTelegram:
    def __init__(self): self.sent = []
    def __call__(self, req):
        b = json.loads(req.content); self.sent.append((str(req.url).split('/bot')[1].split('/')[0], str(b.get('chat_id')), b.get('text', '')))
        return httpx.Response(200, json={'ok': True})


class TelegramClientsTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(os.path.join(tempfile.mkdtemp(), 't.sqlite')); self.tg = FakeTelegram()
        self.cfg = cfg(admin_token='adm', telegram_bot_token='MAIN', telegram_client_bot_token='CLIENTBOT')
        self.n = Notifier(self.cfg, self.db, httpx.AsyncClient(transport=httpx.MockTransport(self.tg)))
        self.key = new_key(); self.cid = self.db.add_client('Juan', key_hash(self.key), time.time() + 30 * 86400)

    def cmd(self, text, chat='client:42'):
        return asyncio.run(handle_command(self.cfg, self.db, self.n, chat, text, lambda k: [], client_bot=True))

    def test_start_alerts_and_expiry(self):
        self.assertFalse(self.cmd('/start')); self.assertIn('for subscribers', self.tg.sent[-1][2])
        self.assertTrue(self.cmd('/start na_wrong'))                       # had a key: the caller deletes the message
        self.assertTrue(self.cmd(f'/start {self.key}'))
        self.assertEqual(self.tg.sent[-1][:2], ('CLIENTBOT', '42')); self.assertIn('Access until', self.tg.sent[-1][2])
        self.assertEqual(self.db.chat_info('client:42'), ('high', self.cid))
        self.cmd('/min regular'); self.assertEqual(self.db.chat_info('client:42')[0], 'regular')
        self.db.add_chat('99', 'high')                                     # the owner's chat on the main bot
        asyncio.run(self.n.telegram('client:42', 'hello')); asyncio.run(self.n.telegram('99', 'hi'))
        self.assertEqual(self.tg.sent[-2:], [('CLIENTBOT', '42', 'hello'), ('MAIN', '99', 'hi')])
        self.db._q('UPDATE clients SET expires_t = ? WHERE id = ?', (time.time() - 1, self.cid))
        self.assertEqual([c for c, _ in self.db.chats()], ['99'])          # no alerts for an expired client
        self.cmd('/last'); self.assertIn('Your access has ended', self.tg.sent[-1][2])
        self.assertTrue(self.cmd(f'/start {self.key}')); self.assertIn('expired or was disabled', self.tg.sent[-1][2])
        self.db.extend_client(self.cid, 30 * 86400, time.time())
        self.assertIn('client:42', [c for c, _ in self.db.chats()])        # renewing brings the chat back, same tier
        self.assertEqual(self.db.chat_info('client:42')[0], 'regular')

    def test_key_pasted_alone(self):
        self.assertEqual(as_command(self.key, True), '/start ' + self.key)
        self.assertEqual(as_command(self.key, False), self.key)              # main bot: unchanged
        self.assertEqual(as_command('hello', True), 'hello')
        self.assertTrue(self.cmd(as_command(self.key, True))); self.assertIn('Access until', self.tg.sent[-1][2])

    def test_owner_key_and_reminder(self):
        self.assertTrue(self.cmd('/start adm', chat='client:7')); self.assertIn('Alerts on', self.tg.sent[-1][2])
        self.cmd(f'/start {self.key}')
        self.db._q('UPDATE clients SET expires_t = ? WHERE id = ?', (time.time() + 2 * 86400, self.cid))
        asyncio.run(remind_expiring(self.cfg, self.db, self.n, time.time())); asyncio.run(remind_expiring(self.cfg, self.db, self.n, time.time()))
        rem = [s for s in self.tg.sent if 'access ends in' in s[2]]
        self.assertEqual(len(rem), 1); self.assertEqual(rem[0][:2], ('CLIENTBOT', '42'))


if __name__ == '__main__':
    unittest.main()
