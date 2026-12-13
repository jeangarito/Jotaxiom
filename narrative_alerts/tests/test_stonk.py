"""Stonk.fun coins (Raydium LaunchLab): rated like pump.fun coins, marked as Stonk.fun, linked to STONK_LINK, no pump referral."""
import asyncio, os, tempfile, time, unittest
from tests.helpers import cfg, organic_trades, FakeStore
from tests.test_engine_app import FakeNotifier, FakeJudge, FakeX, no_meta
import narrative_alerts.engine as eng
from narrative_alerts.app import seen_by_feed
from narrative_alerts.db import DB
from narrative_alerts.engine import Engine
from narrative_alerts.notify import alert_text


class StonkTest(unittest.TestCase):
    def test_rated_and_linked(self):
        tmp = tempfile.mkdtemp(); db = DB(os.path.join(tmp, 't.sqlite')); t0 = time.time() - 300
        store = FakeStore({'S1': t0}, {'S1': organic_trades(t0)},
                          {'S1': {'name': 'Bunkercoin', 'symbol': 'BUNK', 'uri': 'https://j7m.io/m.json', 'creator': 'DEV', 'launchpad': 'stonk'}})
        eng.fetch_metadata = no_meta

        async def no_image(client, url, *a): return None
        eng.fetch_image = no_image
        c = cfg(min_trades=40, min_unique_buyers=20, min_mc_sol=1, stonk_link='https://stonk.example/t/{mint}')
        notifier = FakeNotifier(); e = Engine(c, store, db, None, FakeX(), FakeJudge(90), notifier)
        self.assertEqual(e.candidates(time.time()), ['S1'])
        row = asyncio.run(e.evaluate('S1'))
        self.assertEqual(row['status'], 'rated'); self.assertEqual(len(notifier.sent), 1)
        self.assertEqual(db.feed()[0]['data']['launchpad'], 'stonk')
        self.assertEqual(c.pump_url('S1', 'stonk'), 'https://stonk.example/t/S1'); self.assertEqual(c.pump_url('S1'), 'https://pump.fun/coin/S1')
        txt = alert_text(row, c.pump_url('S1', 'stonk'), 'jotax5')
        self.assertIn('<b>See on Stonk</b>', txt); self.assertIn('Launched on Stonk.fun', txt); self.assertNotIn('jotax5', txt)
        seen = seen_by_feed(store, 'S1', c, time.time())
        self.assertEqual(seen['launchpad'], 'stonk')


if __name__ == '__main__':
    unittest.main()
