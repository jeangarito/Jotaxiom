"""Paper wallet: buys every Buying now alert, sells only at the stop loss, the owner sells the rest."""
import asyncio, os, tempfile, threading, unittest
from types import SimpleNamespace
from narrative_alerts.db import DB
from narrative_alerts.paper import PaperWallet

SOL = 60.0
P0 = 1e-7                       # ~$6,000 MC at $60/SOL


class Store:
    def __init__(self):
        self.lock = threading.Lock(); self.trades = {}; self.migrated = set()

    def price(self, m, t, p):
        self.trades.setdefault(m, []).append({'t': t, 'price': p, 'sol_curve': True})


def cfg(**kw):
    c = dict(paper_only_rated=True, paper_lock_profit=True, paper_refill=True, paper_only_healthy=True, paper_max_late_s=60.0, paper_size_sol=2.0, paper_start_sol=20.0, paper_stop_pct=30.0, paper_latency_s=2.0, paper_since='',
             scan_fee_pct=2.25, scan_tx_cost_sol=0.0042)
    c.update(kw); return SimpleNamespace(**c)


def setup(**kw):
    db = DB(os.path.join(tempfile.mkdtemp(), 'p.sqlite')); st = Store()
    return db, st, PaperWallet(cfg(**kw), st, db, None)


def alert(db, m, t, rated=True):
    db.add_mc_alert({'mint': m, 'symbol': m, 't': t, 'mc_usd': 6000, 'mc_sol': P0 * 1e9, 'sol_usd': SOL})
    if rated:
        rate(db, m, t - 1)


def rate(db, m, t, status='rated', tier='regular'):
    db.add_eval({'mint': m, 'symbol': m, 'evaluated_t': t, 'status': status, 'tier': tier, 'safety_passed': status != 'blocked', 'data': {}})


class PaperWalletTest(unittest.TestCase):
    def test_buys_the_alert_and_holds_through_a_big_run(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1100, P0 * 10)                      # 10x: the wallet does not take profit
        asyncio.run(w.step(1101))
        pg = w.page(SOL)
        self.assertEqual(pg['open_n'], 1); self.assertEqual(pg['closed_n'], 0)
        self.assertAlmostEqual(pg['cash_sol'], 20.0, places=4); self.assertAlmostEqual(pg['refilled_sol'], 2.0042, places=4)
        self.assertGreater(pg['open'][0]['x'], 9.9)
        self.assertGreater(pg['equity_sol'], 30)

    def test_stop_loss_at_minus_30_percent_only(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1050, P0 * 0.75); asyncio.run(w.step(1051))       # −25%: still held
        self.assertEqual(w.page(SOL)['open_n'], 1)
        st.price('A', 1060, P0 * 0.69); asyncio.run(w.step(1061))       # −31%: stopped out
        pg = w.page(SOL)
        self.assertEqual(pg['open_n'], 0); self.assertEqual(pg['stops'], 1)
        self.assertLess(pg['closed'][0]['pnl_sol'], -0.6)

    def test_owner_sells_by_hand(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1100, P0 * 2)
        pid = w.page(SOL)['open'][0]['id']
        res = asyncio.run(w.sell(pid, 1101))
        self.assertGreater(res['pnl_sol'], 1.0)
        pg = w.page(SOL)
        self.assertEqual(pg['closed'][0]['reason'], 'manual'); self.assertEqual(pg['open_n'], 0)
        self.assertIsNone(asyncio.run(w.sell(pid, 1102)))              # already sold

    def test_not_alerted_coins_are_never_bought_and_cash_runs_out(self):
        db, st, w = setup(paper_start_sol=5.0, paper_refill=False)
        st.price('X', 1000, P0)                                          # no alert: never bought
        for i, m in enumerate('ABC'):
            st.price(m, 1000 + i, P0); alert(db, m, 1000 + i)
        asyncio.run(w.step(1010))
        pg = w.page(SOL)
        self.assertEqual(pg['open_n'], 2); self.assertEqual(pg['skipped_n'], 1)
        self.assertNotIn('X', [o['mint'] for o in pg['open']])

    def test_old_alerts_are_not_bought_after_a_restart(self):
        db, st, w = setup()
        st.price('OLD', 1000, P0); alert(db, 'OLD', 1000)
        st.price('NEW', 4590, P0); alert(db, 'NEW', 4590)
        asyncio.run(w.step(4600))                                        # restart an hour later
        pg = w.page(SOL)
        self.assertEqual([o['mint'] for o in pg['open']], ['NEW']); self.assertEqual(pg['skipped_n'], 0)

    def test_a_wbtc_pair_price_is_converted_from_usd_not_read_as_sol(self):
        from narrative_alerts.market import parse_dexscreener
        pair = {'chainId': 'solana', 'baseToken': {'address': 'S'}, 'quoteToken': {'address': '3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh'},
                'dexId': 'raydium', 'priceNative': '1.039e-10', 'priceUsd': '0.0000055', 'marketCap': 5500, 'liquidity': {'usd': 9000}}
        t = parse_dexscreener([pair], 'S')
        self.assertIsNone(t['price_sol'])
        self.assertAlmostEqual(PaperWallet._dex_price_sol(t, 190.0), 0.0000055 / 190)
        self.assertIsNone(PaperWallet._dex_price_sol(t, None))           # no SOL/USD: no reading rather than a wrong one

    def test_risky_and_blocked_alerts_are_skipped(self):
        db, st, w = setup()
        st.price('R', 1000, P0); db.add_mc_alert({'mint': 'R', 'symbol': 'R', 't': 1000, 'mc_usd': 6000, 'risk': 'risky'})
        st.price('B', 1000, P0); alert(db, 'B', 1000)
        db.add_eval({'mint': 'B', 'symbol': 'B', 'evaluated_t': 999, 'status': 'blocked', 'safety_passed': False, 'data': {}})
        st.price('OK', 1000, P0); alert(db, 'OK', 1000)
        asyncio.run(w.step(1003))
        pg = w.page(SOL)
        self.assertEqual([o['mint'] for o in pg['open']], ['OK'])
        self.assertEqual(pg['skipped_by'], {'risky alert': 1, 'blocked by the app': 1})

    def test_refill_keeps_cash_at_the_start_and_profit_takes_it_out(self):
        db, st, w = setup(paper_start_sol=5.0)
        for i, m in enumerate('ABCD'):
            st.price(m, 1000 + i, P0); alert(db, m, 1000 + i)
        asyncio.run(w.step(1010))
        pg = w.page(SOL)
        self.assertEqual(pg['open_n'], 4); self.assertEqual(pg['skipped_n'], 0)
        self.assertGreaterEqual(pg['cash_sol'], 5.0 - 1e-6)
        self.assertGreater(pg['refills_n'], 0)
        self.assertAlmostEqual(pg['pnl_sol'], pg['equity_sol'] - 5.0 - pg['refilled_sol'], places=3)
        self.assertLess(pg['pnl_sol'], 0)                                 # costs only: nothing moved yet

    def test_paused_wallet_buys_nothing_but_stops_still_work(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        w.set_paused(True, 1004)
        st.price('B', 1010, P0); alert(db, 'B', 1010)
        st.price('A', 1011, P0 * 0.6)
        asyncio.run(w.step(1012))
        pg = w.page(SOL)
        self.assertTrue(pg['paused']); self.assertEqual(pg['open_n'], 0); self.assertEqual(pg['stops'], 1)
        self.assertNotIn('B', [c['mint'] for c in pg['closed']])
        w.set_paused(False)
        self.assertFalse(w.page(SOL)['paused'])

    def test_lock_levels(self):
        db, st, w = setup()
        self.assertEqual([w.lock_x(x) for x in (1.9, 2, 3.9, 4, 7.9, 8, 17, 33)], [None, 1.5, 1.5, 2, 2, 4, 8, 16])

    def test_a_17x_that_falls_back_is_sold_at_8x(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1100, P0 * 17); asyncio.run(w.step(1101))           # peak 17x: 8x locked, still held
        st.price('A', 1200, P0 * 9); asyncio.run(w.step(1201))
        self.assertEqual(w.page(SOL)['open'][0]['lock_x'], 8.0)
        st.price('A', 1300, P0 * 7.9); asyncio.run(w.step(1301))          # under 8x: sold
        pg = w.page(SOL)
        self.assertEqual(pg['open_n'], 0); self.assertEqual(pg['closed'][0]['reason'], 'locked_profit'); self.assertEqual(pg['locked'], 1)
        self.assertGreater(pg['closed'][0]['pnl_sol'], 2 * 5)

    def test_big_run_test_does_not_lock_before_falling(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1100, P0 * 2.5); asyncio.run(w.step(1101))
        st.price('A', 1110, P0 * 1.6); asyncio.run(w.step(1111))          # above the 1.5x lock: held
        self.assertEqual(w.page(SOL)['open_n'], 1)

    def test_a_stale_curve_price_is_not_used_for_the_stop(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1010, P0 * 0.5)                                    # last trade seen; then the feed hears nothing
        self.assertEqual(w._curve('A', 1030)[0], P0 * 0.5)
        self.assertEqual(w._curve('A', 1100), (None, None))               # 90 s old: DexScreener decides instead

    def test_only_coins_the_app_rated_are_bought(self):
        db, st, w = setup()
        for m, status, tier in (('NOX', 'no_x_link', None), ('COPY', 'copy_skipped', None), ('VBAD', 'rated', 'very_bad'), ('OK', 'rated', 'low')):
            st.price(m, 1000, P0); alert(db, m, 1000, rated=False); rate(db, m, 999, status, tier)
        st.price('NEW', 1000, P0); alert(db, 'NEW', 1000, rated=False)                 # not checked yet: waits for its rating
        asyncio.run(w.step(1003))
        pg = w.page(SOL)
        self.assertEqual(sorted(o['mint'] for o in pg['open']), ['OK', 'VBAD'])          # a very bad narrative is bought too
        self.assertEqual(pg['skipped_by'], {'no X link': 1, 'copy of another token': 1})
        rate(db, 'NEW', 1100); st.price('NEW', 1100, P0 * 1.2)                          # rated later: bought then, at that price
        asyncio.run(w.step(1103))
        new = [o for o in w.page(SOL)['open'] if o['mint'] == 'NEW'][0]
        self.assertGreater(new['opened_t'], 1100)

    def test_never_rated_coin_is_skipped_after_30_minutes(self):
        db, st, w = setup()
        st.price('TNN', 1000, P0); alert(db, 'TNN', 1000, rated=False)
        asyncio.run(w.step(1003)); self.assertEqual(w.page(SOL)['skipped_n'], 0)
        asyncio.run(w.step(1000 + 1801))
        self.assertEqual(w.page(SOL)['skipped_by'], {'not checked by the app': 1})

    def test_a_dump_through_the_lock_is_labelled(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1100, P0 * 2.65); asyncio.run(w.step(1101))
        st.price('A', 1102, P0 * 0.58); asyncio.run(w.step(1103))        # from 2.65x to 0.58x in one move
        self.assertEqual(w.page(SOL)['closed'][0]['reason'], 'lock_gapped')

    def test_a_quiet_coin_can_still_be_sold(self):
        db, st, w = setup()
        st.price('Q', 1000, P0); alert(db, 'Q', 1000)
        asyncio.run(w.step(1003))
        pid = w.page(SOL)['open'][0]['id']
        res = asyncio.run(w.sell(pid, now=1000 + 900))                  # no trade for 15 min, no market
        self.assertNotIn('error', res)
        self.assertEqual(w.page(SOL)['closed'][0]['reason'], 'manual')

    def test_a_coin_with_no_price_at_all_is_sold_at_the_last_one_seen(self):
        db, st, w = setup()
        st.price('D', 1000, P0); alert(db, 'D', 1000)
        asyncio.run(w.step(1003))
        pid = w.page(SOL)['open'][0]['id']
        with st.lock:
            st.trades.pop('D', None)                                        # a restart: the feed no longer holds it
        res = asyncio.run(w.sell(pid, now=1000 + 86400 * 2))
        self.assertNotIn('error', res)
        self.assertEqual(w.page(SOL)['closed'][0]['reason'], 'manual_last_price')

    def test_owner_gets_a_telegram_message_for_each_buy_and_sale(self):
        db, st, w = setup(telegram_chat_id='111,222')
        sent = []
        class N:
            async def telegram(self, chat, text, preview=False): sent.append((chat, text)); return True
        w.notifier = N()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        st.price('A', 1100, P0 * 0.5); asyncio.run(w.step(1101))
        self.assertEqual([c for c, _ in sent], ['111', '111'])          # the owner's chat only
        self.assertIn('Paper BUY', sent[0][1]); self.assertIn('regular', sent[0][1])
        self.assertIn('Paper SELL', sent[1][1]); self.assertIn('stop loss', sent[1][1])

    def test_no_chat_no_message(self):
        db, st, w = setup(telegram_chat_id='', paper_notify_chat='')
        class N:
            async def telegram(self, chat, text, preview=False): raise AssertionError('sent')
        w.notifier = N()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))

    def test_stop_sells_at_the_first_trade_under_it_not_at_the_next_check(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        for t, x in ((1005, 0.95), (1006, 0.58), (1007, 0.40), (1009, 0.30)):   # crosses -40% at 0.58, keeps falling
            st.price('A', t, P0 * x)
        asyncio.run(w.step(1013))
        c = w.rows("status = 'closed'")[0]
        self.assertEqual(c['reason'], 'stop_loss')
        self.assertAlmostEqual(c['exit_price'] / P0, 0.58, places=3); self.assertEqual(c['closed_t'], 1006)

    def test_lock_sells_at_the_first_trade_under_it(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        for t, x in ((1005, 2.6), (1006, 1.45), (1007, 1.1)):
            st.price('A', t, P0 * x)
        asyncio.run(w.step(1013))
        c = w.rows("status = 'closed'")[0]
        self.assertEqual(c['reason'], 'locked_profit'); self.assertAlmostEqual(c['exit_price'] / P0, 1.45, places=3)

    def test_reset_hides_older_positions(self):
        db, st, w = setup()
        st.price('A', 1000, P0); alert(db, 'A', 1000)
        asyncio.run(w.step(1003))
        w2 = PaperWallet(cfg(paper_since='2000'), st, db, None)
        self.assertEqual(w2.page(SOL)['open_n'], 0); self.assertEqual(w2.page(SOL)['cash_sol'], 20.0)


if __name__ == '__main__':
    unittest.main()
