import logging, unittest
from tests.helpers import cfg  # noqa: F401  (path set-up)
from narrative_alerts.logsafe import mask, Mask


class LogSafe(unittest.TestCase):
    def test_mask(self):
        s = mask('HTTP Request: POST https://mainnet.helius-rpc.com/?api-key=abc-123 "HTTP/1.1 200 OK"')
        self.assertNotIn('abc-123', s); self.assertIn('api-key=***', s)
        self.assertNotIn('AAH', mask('https://api.telegram.org/bot123456:AAHsecret_x-y/sendMessage'))
        self.assertNotIn('tok_en', mask('https://discord.com/api/webhooks/123/tok_en?wait=true'))
        self.assertEqual(mask('nothing secret here'), 'nothing secret here')

    def test_filter(self):
        r = logging.LogRecord('httpx', logging.INFO, '', 0, 'GET %s', ('wss://x/?api-key=SECRET',), None)
        Mask().filter(r); self.assertNotIn('SECRET', r.getMessage())
        for name in ('httpx', 'httpx2', 'httpcore.http11'):
            self.assertFalse(Mask().filter(logging.LogRecord(name, logging.INFO, '', 0, 'HTTP Request: POST x', None, None)))
        self.assertTrue(Mask().filter(logging.LogRecord('httpx2', logging.WARNING, '', 0, 'retry', None, None)))
        self.assertTrue(Mask().filter(logging.LogRecord('engine', logging.INFO, '', 0, 'rated', None, None)))


if __name__ == '__main__':
    unittest.main()
