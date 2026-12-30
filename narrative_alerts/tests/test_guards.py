"""Quote price guard for huge jumps and the DexScreener batch cache trim."""
import asyncio, unittest
from types import SimpleNamespace
from narrative_alerts.engine import Engine
from narrative_alerts.market import Market


class QuoteGuardTest(unittest.TestCase):
    def guard(self):
        e = Engine.__new__(Engine); e.quote_jumps = {}
        return e

    def test_3x_to_100x_needs_three_readings(self):
        e = self.guard()
        self.assertFalse(e._quote_price_ok('Q', 10.0, 1.0, 'Q'))
        self.assertFalse(e._quote_price_ok('Q', 10.0, 1.0, 'Q'))
        self.assertTrue(e._quote_price_ok('Q', 10.0, 1.0, 'Q'))

    def test_over_100x_needs_twenty_readings(self):
        e = self.guard()
        for _ in range(19):
            self.assertFalse(e._quote_price_ok('Q', 1.0, 2794.0, 'Q'))     # Pilly: 2,794x drop that came back 5 min later
        self.assertTrue(e._quote_price_ok('Q', 1.0, 2794.0, 'Q'))

    def test_a_huge_jump_that_reverts_is_never_used(self):
        e = self.guard()
        for _ in range(10):
            self.assertFalse(e._quote_price_ok('Q', 1.0, 2794.0, 'Q'))
        self.assertTrue(e._quote_price_ok('Q', 2790.0, 2794.0, 'Q'))      # back to normal: the bad level is forgotten
        self.assertNotIn('Q', e.quote_jumps)


class TokCacheTest(unittest.TestCase):
    def test_batch_lookups_do_not_grow_the_cache_forever(self):
        m = Market.__new__(Market); m._tok = {f'M{i}': (0, {}) for i in range(5000)}
        m._trim_tok()
        self.assertLessEqual(len(m._tok), 1500)
        self.assertIn('M4999', m._tok)


class RunnerMembersTest(unittest.TestCase):
    def test_board_members_survive_a_restart(self):
        import os, tempfile, json
        from narrative_alerts.db import DB
        from narrative_alerts.runners import RunnerBoard
        db = DB(os.path.join(tempfile.mkdtemp(), 'r.sqlite'))
        db.put('runner_members', json.dumps({'SOCK': {'joined': 1.0, 'peak_x': 59.0}}))
        self.assertEqual(RunnerBoard(SimpleNamespace(), db, None).members['SOCK']['peak_x'], 59.0)


if __name__ == '__main__':
    unittest.main()
