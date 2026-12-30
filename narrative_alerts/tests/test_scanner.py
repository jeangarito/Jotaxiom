"""Scanner paper trading: the owner's Terminal rules (age, top 10, bundle, $5k, buy flow) replayed on every coin."""
import asyncio, os, tempfile, threading, unittest
from narrative_alerts import scanner
from narrative_alerts.db import DB

SOL = 60.0                      # $5,000 = 83.3 SOL market cap = price 8.33e-8
R = scanner.Rules(fee_pct=1.25, tx_cost_sol=0.0005, latency_s=2.0)


def tr(t, w, side, sol, price, slot=None):
    return {'t': float(t), 'slot': slot if slot is not None else int(t) + 10, 'wallet': w, 'side': side, 'sol': sol,
            'tokens': sol / price, 'price': price}


def launch():
    return [tr(0, 'DEV', 'buy', 1.0, 3e-8, slot=0)]


def climb(t0=10, n=12, p0=5e-8, p1=1e-7, sol=2.0):
    """n buyers of `sol` each, 5 s apart, price going from p0 to p1."""
    return [tr(t0 + 5 * k, f'B{k}', 'buy', sol, p0 + (p1 - p0) * k / (n - 1)) for k in range(n)]


class SimulateTest(unittest.TestCase):
    def test_enters_on_flow_and_sells_in_two_parts_when_sellers_win(self):
        L = launch() + climb()                                        # ends t=65 at 1e-7 (~$6,000)
        L += [tr(110 + 5 * k, f'C{k}', 'buy', 1.0, 1.1e-7 + 0.05e-7 * k) for k in range(6)]     # still buying, up to 1.35e-7
        L += [tr(200, 'B0', 'sell', 3.0, 1.25e-7), tr(260, 'B1', 'sell', 3.0, 1.15e-7), tr(4000, 'B2', 'sell', 1.0, 1e-7)]
        r = scanner.simulate(L, 0.0, SOL, R)
        self.assertIsNotNone(r)
        self.assertGreaterEqual(r['entry_mc_usd'], 5000)
        self.assertGreaterEqual(r['buy_usd_1m'], 1000)
        self.assertEqual(r['exits'], ['sellers_half', 'sellers_rest'])
        self.assertFalse(r['added'])
        self.assertLessEqual(r['top10_pct'], 40)

    def test_no_entry_below_the_buy_flow(self):
        L = launch() + climb(sol=0.5)                                 # $30 a buy: never $1,000 in a minute
        self.assertIsNone(scanner.simulate(L, 0.0, SOL, R))

    def test_no_entry_when_top10_holds_too_much(self):
        L = launch() + [tr(5, 'WHALE', 'buy', 30.0, 4e-8)] + climb()     # one wallet with 75% of the supply
        self.assertIsNone(scanner.simulate(L, 0.0, SOL, R))

    def test_no_entry_after_the_first_hour(self):
        L = launch() + climb(t0=3700)
        self.assertIsNone(scanner.simulate(L, 0.0, SOL, R))

    def test_bundle_over_the_limit_blocks(self):
        L = launch() + [tr(0.5, f'S{k}', 'buy', 5.0, 4e-8, slot=0) for k in range(9)] + climb()   # others take ~10% each in block 0
        rules = scanner.Rules(max_top10_pct=100, latency_s=2.0)
        self.assertIsNone(scanner.simulate(L, 0.0, SOL, rules))

    def test_stop_loss(self):
        L = launch() + climb() + [tr(105, 'X', 'sell', 0.1, 0.5e-7), tr(4000, 'Y', 'buy', 0.1, 0.45e-7)]
        r = scanner.simulate(L, 0.0, SOL, R)
        self.assertEqual(r['exits'][0], 'stop_loss')
        self.assertLess(r['ret_pct'], -30)

    def test_whale_buy_adds_once_in_profit(self):
        L = launch() + climb() + [tr(120, 'W1', 'buy', 4.0, 1.3e-7), tr(130, 'W2', 'buy', 5.0, 1.6e-7), tr(140, 'C', 'buy', 0.2, 1.7e-7)]
        r = scanner.simulate(L, 0.0, SOL, R)
        self.assertTrue(r['added'])
        self.assertAlmostEqual(r['cost_sol'], 1.0 + 0.5 + 2 * 0.0005, places=4)
        self.assertEqual(r['exits'], ['end_of_hold'])
        self.assertGreater(r['ret_pct'], 0)

    def test_migration_sells_at_the_last_curve_price(self):
        L = launch() + climb() + [tr(150, 'M', 'buy', 2.0, 1.2e-7)]
        r = scanner.simulate(L, 0.0, SOL, R, migrated_t=160.0)
        self.assertEqual(r['exits'], ['migrated'])

    def test_quote_paired_coin_counts(self):
        L = [{**x, 'q': 'SPCX'} for x in launch() + climb()]
        r = scanner.simulate(L, 0.0, SOL, R)
        self.assertTrue(r['quoted'])


class Store:
    def __init__(self):
        self.lock = threading.Lock(); self.created = {}; self.trades = {}; self.migrated = {}; self.meta = {}


class PaperTest(unittest.TestCase):
    def test_step_replays_once_after_two_hours_and_reports(self):
        db = DB(os.path.join(tempfile.mkdtemp(), 's.sqlite')); st = Store()
        st.created['MINT'] = 1000.0; st.trades['MINT'] = [{**x, 't': x['t'] + 1000} for x in launch() + climb()]
        st.meta['MINT'] = {'symbol': 'TEST'}
        st.created['DULL'] = 1000.0; st.trades['DULL'] = [{**x, 't': x['t'] + 1000} for x in launch()]

        class C:
            scan_paper = True
            scan_only_alerted = False
        p = scanner.ScannerPaper(C(), st, db); p.started_t = 0
        self.assertEqual(asyncio.run(p.step(1000.0 + 3600, SOL)), 0)                 # too early
        self.assertEqual(asyncio.run(p.step(1000.0 + p.rules.replay_after_s, SOL)), 1)
        self.assertEqual(asyncio.run(p.step(1000.0 + p.rules.replay_after_s + 60, SOL)), 0)   # once
        rows = db.scan_trades(0)
        self.assertEqual(len(rows), 1); self.assertEqual(rows[0]['groups'], ['all', 'sol', 'not_checked'])
        self.assertEqual(rows[0]['result']['symbol'], 'TEST')
        rep = scanner.report(rows)
        self.assertEqual(rep['trades_simulated'], 1)
        self.assertIn('scanner trades simulated: 1', scanner.format_table(rep))

    def test_coins_launched_before_the_process_are_skipped(self):
        db = DB(os.path.join(tempfile.mkdtemp(), 's.sqlite')); st = Store()
        st.created['MINT'] = 1000.0; st.trades['MINT'] = [{**x, 't': x['t'] + 1000} for x in launch() + climb()]

        class C:
            scan_paper = True
        p = scanner.ScannerPaper(C(), st, db); p.started_t = 2000.0
        self.assertEqual(asyncio.run(p.step(1000.0 + p.rules.replay_after_s, SOL)), 0)


if __name__ == '__main__':
    unittest.main()


class OnlyAlertedTest(unittest.TestCase):
    """The paper wallet trades only coins the bot alerted (Buying now = safety passed), and not before that alert."""
    def setup(self):
        db = DB(os.path.join(tempfile.mkdtemp(), 's.sqlite')); st = Store()
        st.created['MINT'] = 1000.0; st.trades['MINT'] = [{**x, 't': x['t'] + 1000} for x in launch() + climb()]
        st.meta['MINT'] = {'symbol': 'TEST'}

        class C:
            scan_paper = True
            scan_only_alerted = True
        p = scanner.ScannerPaper(C(), st, db); p.started_t = 0
        return db, st, p

    def test_blocked_or_unseen_coin_is_not_traded(self):
        db, st, p = self.setup()
        self.assertEqual(asyncio.run(p.step(1000.0 + p.rules.replay_after_s, SOL)), 0)
        self.assertEqual(db.scan_trades(0), [])

    def test_alerted_coin_enters_no_earlier_than_the_alert(self):
        db, st, p = self.setup()
        free = scanner.simulate(st.trades['MINT'], 1000.0, SOL, p.rules)          # where it would enter on its own
        alert_t = free['entry_t'] + 5
        db.add_mc_alert({'mint': 'MINT', 't': alert_t, 'mc_usd': 5000})
        self.assertEqual(asyncio.run(p.step(1000.0 + p.rules.replay_after_s, SOL)), 1)
        self.assertGreaterEqual(db.scan_trades(0)[0]['result']['entry_t'], alert_t)
