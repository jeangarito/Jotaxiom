"""Keep secrets out of the logs: request URLs carry API keys (api-key=...), Telegram bot tokens (/bot<token>/) and Discord
webhook tokens. httpx (and copies of it, such as httpx2) log every request URL at INFO: those lines are dropped; every log line is also masked."""
import logging, re

PATTERNS = [(re.compile(r'(?i)((?:api[-_]?key|token|key|secret)=)[^&\s"\']+'), r'\1***'),
            (re.compile(r'(/bot)\d+:[A-Za-z0-9_-]+'), r'\1***'),
            (re.compile(r'(/webhooks/\d+/)[A-Za-z0-9_-]+'), r'\1***')]


def mask(s: str) -> str:
    for p, r in PATTERNS:
        s = p.sub(r, s)
    return s


class Mask(logging.Filter):
    def filter(self, record):
        if record.levelno < logging.WARNING and record.name.split('.')[0].startswith(('httpx', 'httpcore')):
            return False        # per-request lines of httpx and its copies (httpx2 inside the Anthropic SDK)
        try:
            msg = record.getMessage()
        except Exception:
            return True
        m = mask(msg)
        if m != msg:
            record.msg, record.args = m, None
        return True


def install():
    for name in ('httpx', 'httpcore'):
        logging.getLogger(name).setLevel(logging.WARNING)
    for h in logging.getLogger().handlers:
        h.addFilter(Mask())
