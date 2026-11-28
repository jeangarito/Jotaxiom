import json, os, sys, unittest, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from launch_risk.live import LiveStore
from launch_risk.api import serve
from launch_risk.events import b58
from test_live import note, create_ev, trade_ev, MINT, DEV, B1


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import time
        cls.st = LiveStore(); t0 = time.time() - 120
        cls.st.on_notification(note('s1', 10, create_ev(), trade_ev(DEV, 1, 1.0, 30e6, 31.0, 1.043e9, 1.0)), t0)
        cls.st.on_notification(note('s2', 11, trade_ev(B1, 1, 2.0, 60e6, 33.0, 0.983e9, 3.0)), t0 + 1)
        cls.srv = serve(cls.st, 0); cls.base = f'http://127.0.0.1:{cls.srv.server_address[1]}'

    @classmethod
    def tearDownClass(cls): cls.srv.shutdown()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as r: return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e: return e.code, json.loads(e.read())

    def test_routes(self):
        c, h = self.get('/health'); self.assertEqual(c, 200); self.assertEqual(h['tokens_in_memory'], 1)
        c, r = self.get('/v1/token/' + b58(MINT)); self.assertEqual(c, 200); self.assertEqual(r['symbol'], 'FLY'); self.assertEqual(r['launch']['creator'], b58(DEV))
        c, r = self.get('/v1/token/' + b58(MINT) + '?age=0.5'); self.assertEqual(r['activity']['trades'], 1)
        self.assertEqual(self.get('/v1/token/not-a-mint!')[0], 400); self.assertEqual(self.get('/v1/token/' + '1' * 40)[0], 404)
        self.assertEqual(self.get('/v1/token/' + b58(MINT) + '?age=x')[0], 400); self.assertEqual(self.get('/nope')[0], 404)


if __name__ == '__main__':
    unittest.main()
