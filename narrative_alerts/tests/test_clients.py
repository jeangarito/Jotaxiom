"""Client access keys: one key per client with an expiry, admin-only management, and expired / disabled clients cut off from the
web app, push and Telegram without affecting anyone else."""
import json, os, tempfile, time, unittest
from fastapi.testclient import TestClient
from tests.helpers import cfg
from narrative_alerts.app import create_app
from narrative_alerts.clients import key_hash
from narrative_alerts.db import DB

ADMIN = {'x-access-key': 's3cret'}


class ClientsTest(unittest.TestCase):
    def setUp(self):
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'c.sqlite'))
        self.c = TestClient(create_app(cfg(admin_token='s3cret'), self.db))

    def add(self, name, days=30):
        r = self.c.post('/api/admin/clients', headers=ADMIN, json={'name': name, 'days': days}); self.assertEqual(r.status_code, 200)
        return r.json()

    def test_lifecycle(self):
        a = self.add('Juan'); b = self.add('Ana'); ka = {'x-access-key': a['key']}; kb = {'x-access-key': b['key']}
        self.assertTrue(a['key'].startswith('na_')); self.assertNotEqual(a['key'], b['key'])
        self.assertNotIn(a['key'], json.dumps(self.c.get('/api/admin/clients', headers=ADMIN).json()))   # never shown again
        self.assertIsNone(self.db.client_by_hash(a['key']))                                               # only the hash is stored
        me = self.c.get('/api/me', headers=ka).json(); self.assertEqual((me['role'], me['name']), ('client', 'Juan'))
        self.assertEqual(self.c.get('/api/feed', headers=ka).status_code, 200)
        self.assertEqual(self.c.get('/api/admin/clients', headers=ka).status_code, 403)                  # clients cannot manage keys
        self.assertEqual(self.c.get('/api/feed', headers={'x-access-key': 'na_wrong'}).status_code, 401)
        # push subscriptions belong to the client and stop when the client is disabled
        sub = {'endpoint': 'https://push.example/a', 'keys': {}}
        self.c.post('/api/push/subscribe', headers=ka, json={'subscription': sub, 'min_tier': 'high'})
        self.c.post('/api/push/subscribe', headers=kb, json={'subscription': {**sub, 'endpoint': 'https://push.example/b'}, 'min_tier': 'high'})
        self.assertEqual(len(self.db.pushes()), 2)
        aid = a['client']['id']
        self.c.post(f'/api/admin/clients/{aid}/disable', headers=ADMIN, json={})
        r = self.c.get('/api/feed', headers=ka); self.assertEqual((r.status_code, r.json()['detail']), (401, 'access disabled'))
        self.assertEqual([e for e, _, _ in self.db.pushes()], ['https://push.example/b'])
        self.assertEqual(self.c.get('/api/feed', headers=kb).status_code, 200)                           # Ana unaffected
        self.c.post(f'/api/admin/clients/{aid}/enable', headers=ADMIN, json={})
        self.assertEqual(len(self.db.pushes()), 2)
        # expiry, then +30 days brings the same key back
        self.db._q('UPDATE clients SET expires_t = ? WHERE id = ?', (time.time() - 5, aid))
        r = self.c.get('/api/feed', headers=ka); self.assertEqual(r.json()['detail'], 'access expired'); self.assertEqual(len(self.db.pushes()), 1)
        v = self.c.post(f'/api/admin/clients/{aid}/extend', headers=ADMIN, json={'days': 30}).json()['client']
        self.assertEqual(v['status'], 'active'); self.assertGreater(v['days_left'], 29.9)
        self.assertEqual(self.c.get('/api/feed', headers=ka).status_code, 200)
        # a leaked key is replaced: the old one stops working
        nk = self.c.post(f'/api/admin/clients/{aid}/newkey', headers=ADMIN, json={}).json()['key']
        self.assertEqual(self.c.get('/api/feed', headers=ka).status_code, 401)
        self.assertEqual(self.c.get('/api/feed', headers={'x-access-key': nk}).status_code, 200)

    def test_last_seen_and_ips(self):
        a = self.add('Juan')
        for ip in ('1.1.1.1', '2.2.2.2', '2.2.2.2'):
            self.c.get('/api/feed', headers={'x-access-key': a['key'], 'x-forwarded-for': ip})
        v = self.c.get('/api/admin/clients', headers=ADMIN).json()['items'][0]
        self.assertEqual(v['ips_7d'], 2); self.assertIsNotNone(v['last_seen_t'])

    def test_bad_requests(self):
        self.assertEqual(self.c.post('/api/admin/clients', headers=ADMIN, json={'name': '', 'days': 30}).status_code, 400)
        self.assertEqual(self.c.post('/api/admin/clients/99/extend', headers=ADMIN, json={}).status_code, 404)
        self.assertEqual(self.c.post('/api/admin/clients', json={'name': 'x', 'days': 30}).status_code, 401)

    def test_telegram_chats_follow_client(self):
        a = self.add('Juan'); cid = self.db.client_by_hash(key_hash(a['key']))['id']
        self.db.add_chat('111', 'high', cid); self.db.add_chat('222', 'high')
        self.db.add_chat('111', 'regular')                       # /min keeps the chat's client
        self.db.set_client_active(cid, False)
        self.assertEqual([c for c, _ in self.db.chats()], ['222'])


if __name__ == '__main__':
    unittest.main()
