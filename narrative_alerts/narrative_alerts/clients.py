"""Client access keys: one key per paying client, with a name and an expiry date; can be disabled or extended without touching
anyone else. Only a SHA-256 of each key is stored, so a key is shown once, when it is created (or replaced).

On the server (reads DB_PATH from the environment / .env like the app):
  python -m narrative_alerts.clients add "Juan" --days 30     -> prints the new key once
  python -m narrative_alerts.clients list
  python -m narrative_alerts.clients extend 3 --days 30      -> 30 more days from the current expiry (or from today if expired)
  python -m narrative_alerts.clients disable 3 | enable 3
  python -m narrative_alerts.clients newkey 3                -> replaces a leaked key (the old one stops working)
The same actions are in the web app, on the Clients page, for the admin key (ADMIN_TOKEN)."""
import argparse, hashlib, json, secrets, time

DAY = 86400


def new_key() -> str:
    return 'na_' + secrets.token_urlsafe(18)


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def status(c: dict, now: float | None = None) -> str:
    now = now or time.time()
    if not c['active']:
        return 'disabled'
    return 'active' if c['expires_t'] > now else 'expired'


def view(c: dict, now: float | None = None) -> dict:
    """What the admin sees of a client (never the key or its hash)."""
    now = now or time.time()
    ips = {ip: t for ip, t in (c.get('ips') or {}).items() if t > now - 7 * DAY}
    return {'id': c['id'], 'name': c['name'], 'created_t': c['created_t'], 'expires_t': c['expires_t'], 'status': status(c, now),
            'days_left': round((c['expires_t'] - now) / DAY, 1), 'last_seen_t': c['last_seen_t'], 'ips_7d': len(ips),
            'devices': c.get('devices', 0), 'telegram_chats': c.get('telegram_chats', 0)}


def main():
    from .config import Config
    from .db import DB
    a = argparse.ArgumentParser(description='Client access keys'); sub = a.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('add'); p.add_argument('name'); p.add_argument('--days', type=float, default=30)
    sub.add_parser('list')
    p = sub.add_parser('extend'); p.add_argument('id', type=int); p.add_argument('--days', type=float, default=30)
    for c in ('disable', 'enable', 'newkey'):
        sub.add_parser(c).add_argument('id', type=int)
    o = a.parse_args(); db = DB(Config().db_path); now = time.time()
    if o.cmd == 'add':
        key = new_key(); cid = db.add_client(o.name, key_hash(key), now + o.days * DAY)
        print(f'client {cid} "{o.name}" until {time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now + o.days * DAY))}')
        print(f'key (shown once, give it only to this client): {key}')
    elif o.cmd == 'list':
        for c in db.clients():
            v = view(c, now)
            seen = time.strftime('%Y-%m-%d %H:%M', time.gmtime(v['last_seen_t'])) if v['last_seen_t'] else 'never'
            print(f"{v['id']:>3}  {v['name'][:24]:<24} {v['status']:<8} {v['days_left']:>6} days  last seen {seen} UTC  "
                  f"{v['ips_7d']} IPs/7d  {v['devices']} push devices  {v['telegram_chats']} Telegram")
    elif o.cmd == 'extend':
        c = db.client(o.id) or exit('no such client')
        exp = db.extend_client(o.id, o.days * DAY, now)
        print(f'client {o.id} "{c["name"]}" until {time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(exp))}')
    elif o.cmd in ('disable', 'enable'):
        (db.client(o.id) or exit('no such client')); db.set_client_active(o.id, o.cmd == 'enable'); print(f'client {o.id} {o.cmd}d')
    elif o.cmd == 'newkey':
        (db.client(o.id) or exit('no such client'))
        key = new_key(); db.set_client_key(o.id, key_hash(key)); print(f'new key for client {o.id} (shown once): {key}')


if __name__ == '__main__':
    main()
