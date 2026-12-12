import os, tempfile, time, unittest
from tests.helpers import cfg, FakeStore
from narrative_alerts.db import DB
from narrative_alerts.hot import HotBoard, buy_activity


def buying(t0, n_buyers, sol=0.5, sells=0, start=3e-8, step=1.01):
    """n_buyers different wallets buying after t0 (one trade each), plus a few sells."""
    out, p = [], start
    for i in range(n_buyers):
        p *= step
        out.append({'t': t0 + i, 'slot': i, 'wallet': f'B{i}', 'side': 'buy', 'sol': sol, 'tokens': sol / p, 'price': p})
    for j in range(sells):
        p *= 0.995
        out.append({'t': t0 + n_buyers + j, 'slot': 999 + j, 'wallet': f'B{j}', 'side': 'sell', 'sol': sol / 2, 'tokens': sol / 2 / p, 'price': p})
    return out


class HotTest(unittest.TestCase):
    def board(self, trades, created):
        meta = {m: {'name': m.title(), 'symbol': m.upper(), 'creator': 'DEV' + m} for m in trades}
        self.store = FakeStore(created, trades, meta)
        self.db = DB(os.path.join(tempfile.mkdtemp(), 'h.sqlite'))
        return HotBoard(cfg(hot_enter_buyers=12, hot_enter_net_sol=3, hot_stay_buyers=5, hot_stay_net_sol=0.5), self.store, self.db)

    def test_activity_window(self):
        now = time.time(); tr = buying(now - 900, 10) + buying(now - 100, 8, sells=2)
        a = buy_activity(tr, now, 300)
        self.assertEqual((a['buys'], a['sells'], a['buyers']), (8, 2, 8)); self.assertAlmostEqual(a['net_buy_sol'], 3.5)

    def test_join_rank_stay_leave(self):
        now = time.time()
        b = self.board({'papita': buying(now - 120, 30), 'small': buying(now - 120, 14), 'quiet': buying(now - 120, 6)},
                       {'papita': now - 800, 'small': now - 800, 'quiet': now - 800})
        self.assertEqual([i['mint'] for i in b.update(now)], ['papita', 'small'])     # 15 SOL net > 7 SOL; 6 buyers is not enough to join
        self.assertTrue(b.items[0]['safe'])
        # buying slows: 6 buyers in the window -> under the bar to join, but enough to stay
        later = now + 400
        self.store.trades['small'] += buying(later - 60, 6)
        self.assertEqual([i['mint'] for i in b.update(later)], ['small'])            # papita had no buys in the last 5 min: out
        self.store.trades['small'] += buying(later + 400 - 30, 2)
        self.assertEqual(b.update(later + 400), [])                                  # 2 buyers: leaves

    def test_fake_volume_marked_unsafe(self):
        now = time.time()
        wash = [{'t': now - 200 + i, 'slot': i, 'wallet': f'W{i % 3}', 'side': 'buy' if i % 2 == 0 else 'sell', 'sol': 2.0,
                 'tokens': 1e6, 'price': 3e-8 * (1.001 ** i)} for i in range(60)]
        wash += buying(now - 100, 15, sol=1.0)
        b = self.board({'wash': wash}, {'wash': now - 900})
        items = b.update(now)
        self.assertEqual(len(items), 1); self.assertFalse(items[0]['safe']); self.assertTrue(items[0]['fails'])


if __name__ == '__main__':
    unittest.main()
