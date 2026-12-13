"""Raydium LaunchLab (Stonk.fun) events, from Bunkercoin's real launch transaction."""
import base64, struct, unittest
from launch_risk.events import (LAUNCHLAB_PROGRAM, PUMP_PROGRAM, STONK_PLATFORM, WSOL, LL_POOL_STATE, b58,
                                launchlab_events_from_logs, ll_parse_pool, events_from_logs)
from launch_risk.live import LiveStore

CREATE = ('l9fiCXahc65e9qtsgDIulYDKjTYaF0W2jPHAgeWvxtiaSIPxP7jXjAMco/IcXWCf2AVQHah55xSQJdSxXDkBDQBRLUnU/5vrdaLQ8gaO1uzLBj/RIWFCQYoFPfDixMT85zR5'
          'ToYdr6YGCgAAAEJ1bmtlcmNvaW4EAAAAQlVOSy0AAABodHRwczovL2o3bS5pby9tZXRhZGF0YS8yNWM0MjNkMjFjNmI0ZWFkLmpzb24AAIDGpH6NAwAAeMX7UdEC'
          'AMTi7GQBAAAAAQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=')
TRADE = ('vdt/007mYe5e9qtsgDIulYDKjTYaF0W2jPHAgeWvxtiaSIPxP7jXjAB4xftR0QIADp0OPunPAwCzK/p9AAAAAAAAAAAAAAAAAAAAAAAAAAB9fmlA7IgAABk6jxQAAAAAn9nR'
         'FAAAAAB9fmlA7IgAABtTDQAAAAAAa0w1AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB')
POOL = '7PhUotaV3itcJRicsKMem6njEos3YUJQFFPokMZZJTyD'
MINT = '9Snp4MiofEq7pK5bN8fQPC8LgzR6mgFZaV35qoToDksw'
FRONTIER = '58QyXQ1UDgHh64EiTsCeevVM9cLPqBDNf3qZE6EdfUhZ'


def logs(*data, program=LAUNCHLAB_PROGRAM):
    out = [f'Program J7pourVwqP1VtRNBiFNqbdGxwkx7ta2LHAURURRRJqmd invoke [1]', f'Program {program} invoke [2]']
    out += [f'Program data: {d}' for d in data]
    return out + [f'Program {program} success', 'Program J7pourVwqP1VtRNBiFNqbdGxwkx7ta2LHAURURRRJqmd success']


def pool(quote=FRONTIER, supply=10 ** 15):
    return {'mint': MINT, 'quote_mint': quote, 'base_decimals': 6, 'quote_decimals': 6, 'supply': supply, 'creator': 'D9Z4gmwaP8F4CxGq4XZWQtv4rDP9CxdztGeiWNLsAfk'}


class LaunchLabTest(unittest.TestCase):
    def test_events(self):
        ev = launchlab_events_from_logs(logs(CREATE, TRADE))
        self.assertEqual([k for k, _ in ev], ['C', 'T'])
        c, t = ev[0][1], ev[1][1]
        self.assertEqual((c['pool'], c['name'], c['symbol'], c['decimals'], c['curve']), (POOL, 'Bunkercoin', 'BUNK', 6, 0))
        self.assertEqual((c['supply'], c['total_base_sell']), (10 ** 15, 793100000000000))
        self.assertEqual(c['raise'], 5988213444)
        self.assertEqual((t['pool'], t['side'], t['status'], t['amount_in'], t['amount_out']), (POOL, 'buy', 0, 349297055, 150548274314877))

    def test_other_program_ignored(self):
        """pump.fun's TradeEvent has the same discriminator: lines emitted by another program are not LaunchLab's."""
        self.assertEqual(launchlab_events_from_logs(logs(TRADE, program=PUMP_PROGRAM)), [])

    def test_pool_account(self):
        d = bytearray(8 + 101 + 40 + 7 * 32 + 70); d[:8] = LL_POOL_STATE; d[8 + 10] = 6; d[8 + 11] = 6
        struct.pack_into('<Q', d, 8 + 13, 10 ** 15)
        o = 8 + 133
        for k in (b'\x01' * 32, bytes(range(1, 33)), bytes(range(2, 34)), bytes(range(3, 35))):
            d[o:o + 32] = k; o += 32
        p = ll_parse_pool(bytes(d))
        self.assertEqual(p['supply'], 10 ** 15); self.assertEqual(p['mint'], b58(bytes(range(2, 34)))); self.assertEqual(p['quote_mint'], b58(bytes(range(3, 35))))
        self.assertIsNone(ll_parse_pool(b'\0' * len(d)))

    def test_store_quote_paired(self):
        s = LiveStore(); ev = launchlab_events_from_logs(logs(CREATE, TRADE))
        s.add_launchlab('C', ev[0][1], pool(), 1000.0, 1)
        s.add_launchlab('T', ev[1][1], pool(), 1001.0, 2, 'W1')
        self.assertEqual(s.meta[MINT]['launchpad'], 'stonk'); self.assertEqual(s.meta[MINT]['quote'], FRONTIER)
        x = s.trades[MINT][-1]
        self.assertFalse(x['sol_curve']); self.assertEqual(x['wallet'], 'W1')
        s.set_quote(FRONTIER, 'FRONTIER', 6, 0.0142)          # SOL per FRONTIER
        self.assertTrue(x['sol_curve'])
        self.assertAlmostEqual(x['sol'], 349.297055 * 0.0142, places=6)
        mc_frontier = (2113547187 + 344930841) / (1073025605606670 - 150548274314877) * 1e9     # (vq + rq) / (vb - rb) x supply
        self.assertAlmostEqual(x['price'] * 1e9, mc_frontier * 0.0142, places=3)
        self.assertAlmostEqual(x['rtok'], (793100000000000 - 150548274314877) / 1e6)

    def test_store_sol_and_supply(self):
        """A SOL-paired LaunchLab coin with a 2B supply: market cap still = price x 1B on the store's scale."""
        s = LiveStore(); ev = launchlab_events_from_logs(logs(CREATE, TRADE))
        s.add_launchlab('C', ev[0][1], pool(WSOL, 2 * 10 ** 15), 1000.0, 1)
        s.add_launchlab('T', ev[1][1], pool(WSOL, 2 * 10 ** 15), 1001.0, 2, 'W1')
        x = s.trades[MINT][-1]
        self.assertTrue(x['sol_curve']); self.assertNotIn('quote', s.meta[MINT])
        self.assertAlmostEqual(x['price'] * 1e9, (2113547187 + 344930841) / 1e9 / ((1073025605606670 - 150548274314877) / 1e6) * 2e9, places=6)

    def test_orphan_and_order(self):
        s = LiveStore(); ev = launchlab_events_from_logs(logs(CREATE, TRADE))
        s.add_launchlab('T', ev[1][1], pool(), 1002.0, 5, 'W2')
        s.add_launchlab('T', ev[1][1], pool(), 1003.0, 3, 'W1')
        self.assertEqual([x['wallet'] for x in s.trades[MINT]], ['W1', 'W2'])
        self.assertEqual(s.orphan_launchpad[MINT], 'stonk')
        s.add_launchlab('C', ev[0][1], pool(), 1000.0, 1)
        self.assertNotIn(MINT, s.orphan_launchpad); self.assertEqual(len(s.trades[MINT]), 2)

    def test_pump_parser_untouched(self):
        self.assertTrue(STONK_PLATFORM)
        self.assertEqual(len(events_from_logs(logs(CREATE))), 0)


if __name__ == '__main__':
    unittest.main()
