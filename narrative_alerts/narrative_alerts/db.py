"""SQLite: evaluations (one row per token check), web push subscriptions, Telegram chats."""
import json, sqlite3, threading, time


class DB:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS evals (id INTEGER PRIMARY KEY AUTOINCREMENT, mint TEXT, symbol TEXT, name TEXT, created_t REAL,
            evaluated_t REAL, status TEXT, tier TEXT, score REAL, story_score REAL, engagement_score REAL, safety_passed INTEGER,
            alerted INTEGER DEFAULT 0, data TEXT, outcome TEXT);
        CREATE INDEX IF NOT EXISTS evals_mint ON evals(mint, evaluated_t);
        CREATE INDEX IF NOT EXISTS evals_t ON evals(evaluated_t);
        CREATE TABLE IF NOT EXISTS push_subs (endpoint TEXT PRIMARY KEY, sub TEXT, min_tier TEXT, created_t REAL);
        CREATE TABLE IF NOT EXISTS tg_chats (chat_id TEXT PRIMARY KEY, min_tier TEXT, created_t REAL);
        CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS hot_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, mint TEXT UNIQUE, symbol TEXT, name TEXT,
            entered_t REAL, mc_sol REAL, sol_usd REAL, safe INTEGER, tier TEXT, data TEXT, outcome TEXT);
        CREATE INDEX IF NOT EXISTS hot_calls_t ON hot_calls(entered_t);
        CREATE TABLE IF NOT EXISTS discord_posts (key TEXT PRIMARY KEY, kind TEXT, msg_id TEXT, t REAL, mint TEXT, mc_usd REAL,
            peak_usd REAL, last_usd REAL, done INTEGER DEFAULT 0, label TEXT, embed TEXT, result TEXT);
        CREATE TABLE IF NOT EXISTS clients (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, key_hash TEXT UNIQUE, created_t REAL,
            expires_t REAL, active INTEGER DEFAULT 1, last_seen_t REAL, ips TEXT);
        CREATE TABLE IF NOT EXISTS runner_alerts (mint TEXT PRIMARY KEY, t REAL, x REAL, mc_usd REAL, sent INTEGER, data TEXT);
        CREATE TABLE IF NOT EXISTS shadow_trades (mint TEXT PRIMARY KEY, entered_t REAL, safe INTEGER, groups TEXT, results TEXT);
        CREATE INDEX IF NOT EXISTS shadow_trades_t ON shadow_trades(entered_t);
        CREATE TABLE IF NOT EXISTS lab_trades (mint TEXT PRIMARY KEY, created_t REAL, data TEXT);
        CREATE INDEX IF NOT EXISTS lab_trades_t ON lab_trades(created_t);
        CREATE TABLE IF NOT EXISTS mc_alerts (mint TEXT PRIMARY KEY, t REAL, mc_usd REAL, data TEXT);
        CREATE INDEX IF NOT EXISTS mc_alerts_t ON mc_alerts(t);
        CREATE TABLE IF NOT EXISTS scan_trades (mint TEXT PRIMARY KEY, entry_t REAL, groups TEXT, result TEXT);
        CREATE INDEX IF NOT EXISTS scan_trades_t ON scan_trades(entry_t);
        ''')

        for table, col in (('discord_posts', 'long_peak_usd REAL'), ('discord_posts', 'long_peak_t REAL')):   # best price within N days
            try:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN {col}')
            except sqlite3.OperationalError:
                pass
        for table in ('push_subs', 'tg_chats'):        # which client subscribed (NULL = the admin, or from before client keys)
            try:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN client_id INTEGER')
            except sqlite3.OperationalError:
                pass

    def _q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # evaluations
    def add_eval(self, row: dict) -> int:
        with self.lock:
            cur = self.db.execute('''INSERT INTO evals (mint, symbol, name, created_t, evaluated_t, status, tier, score, story_score,
                engagement_score, safety_passed, alerted, data) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (row['mint'], row.get('symbol'), row.get('name'), row.get('created_t'), row['evaluated_t'], row['status'], row.get('tier'),
                 row.get('score'), row.get('story_score'), row.get('engagement_score'), int(bool(row.get('safety_passed'))),
                 int(bool(row.get('alerted'))), json.dumps({**(row.get('data') or {}), **({'sol_usd': row['sol_usd']} if row.get('sol_usd') else {}),
                                                           **({'quote': row['quote']} if row.get('quote') else {}),
                                                           **({'launchpad': row['launchpad']} if row.get('launchpad') else {})},
                                                           ensure_ascii=False)))
            return cur.lastrowid

    def set_alerted(self, eval_id):
        self._q('UPDATE evals SET alerted = 1 WHERE id = ?', (eval_id,))

    def set_outcome(self, eval_id, outcome):
        self._q('UPDATE evals SET outcome = ? WHERE id = ?', (json.dumps(outcome), eval_id))

    def rated_since(self, since, statuses=('rated',)):
        """Every rating made after `since`, oldest first (with statuses, also those evals: e.g. 'no_x_link')."""
        return [self._row(r) for r in self._q(f"SELECT * FROM evals WHERE status IN ({','.join('?' * len(statuses))}) AND evaluated_t > ? "
                                               "ORDER BY id", (*statuses, since))]

    # Hot board entries: the first time each token joined the board, and what its market cap did in the next hour
    def add_hot_call(self, row: dict) -> bool:
        with self.lock:
            cur = self.db.execute('''INSERT OR IGNORE INTO hot_calls (mint, symbol, name, entered_t, mc_sol, sol_usd, safe, tier, data)
                VALUES (?,?,?,?,?,?,?,?,?)''', (row['mint'], row.get('symbol'), row.get('name'), row['entered_t'], row.get('mc_sol'),
                                               row.get('sol_usd'), int(bool(row.get('safe'))), row.get('tier'),
                                               json.dumps(row.get('data') or {}, ensure_ascii=False)))
            return cur.rowcount > 0

    # 'Still climbing' alerts: one row per token, the first time it joined (sent = 0 when it was only recorded, not alerted)
    def add_runner_alert(self, item: dict, t: float, sent: bool) -> bool:
        with self.lock:
            # a row only recorded (sent = 0) is replaced by the real alert; a sent alert is never repeated
            cur = self.db.execute('''INSERT INTO runner_alerts (mint, t, x, mc_usd, sent, data) VALUES (?,?,?,?,?,?)
                ON CONFLICT(mint) DO UPDATE SET t = excluded.t, x = excluded.x, mc_usd = excluded.mc_usd, sent = excluded.sent,
                data = excluded.data WHERE runner_alerts.sent = 0 AND excluded.sent = 1''',
                                  (item['mint'], t, item.get('x'), item.get('mc_usd'), int(sent), json.dumps(item, ensure_ascii=False)))
            return cur.rowcount > 0

    def runner_alert_exists(self, mint):
        """True once a 'Still climbing' alert was really sent for this mint."""
        return bool(self._q('SELECT 1 FROM runner_alerts WHERE mint = ? AND sent = 1', (mint,)))

    def runner_alerts(self, since):
        return [{'mint': r[0], 't': r[1], 'x': r[2], 'mc_usd': r[3], 'sent': bool(r[4])}
                for r in self._q('SELECT mint, t, x, mc_usd, sent FROM runner_alerts WHERE t > ? ORDER BY t', (since,))]

    # Discord posts: one per call; done once its 1-hour result is published (or when the post itself failed)
    def discord_new(self, key):
        return not self._q('SELECT 1 FROM discord_posts WHERE key = ?', (key,))

    def discord_has(self, kind, mint):
        return bool(self._q('SELECT 1 FROM discord_posts WHERE kind = ? AND mint = ?', (kind, mint)))

    def discord_add(self, key, kind, msg_id, t, mint, mc_usd, embed, label):
        self._q('''INSERT OR IGNORE INTO discord_posts (key, kind, msg_id, t, mint, mc_usd, peak_usd, last_usd, done, label, embed)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)''', (key, kind, msg_id, t, mint, mc_usd, mc_usd, mc_usd, 0 if msg_id else 1, label,
                                                     json.dumps(embed, ensure_ascii=False)))

    def discord_open(self):
        keys = ('key', 'kind', 'msg_id', 't', 'mint', 'mc_usd', 'peak_usd', 'last_usd', 'label', 'embed')
        out = [dict(zip(keys, r)) for r in self._q('SELECT key, kind, msg_id, t, mint, mc_usd, peak_usd, last_usd, label, embed '
                                                   'FROM discord_posts WHERE done = 0 ORDER BY t')]
        for p in out: p['embed'] = json.loads(p['embed'] or 'null')
        return out

    def discord_peak(self, key, peak, last):
        self._q('UPDATE discord_posts SET peak_usd = ?, last_usd = ? WHERE key = ?', (peak, last, key))

    def discord_done(self, key, result):
        self._q('UPDATE discord_posts SET done = 1, result = ? WHERE key = ?', (json.dumps(result), key))

    def discord_calls(self, since, until):
        rows = self._q('SELECT kind, label, t, result FROM discord_posts WHERE t >= ? AND t < ? ORDER BY t', (since, until))
        return [{'kind': k, 'label': l, 't': t, 'result': json.loads(r) if r else None} for k, l, t, r in rows]

    _BOARD = 'key, kind, label, t, mint, mc_usd, long_peak_usd, long_peak_t, result'

    def discord_board(self, since, until):
        """Calls made in [since, until) with their base market cap, best price seen since and 1-hour result."""
        rows = self._q(f'SELECT {self._BOARD} FROM discord_posts WHERE t >= ? AND t < ? ORDER BY t', (since, until))
        out = [dict(zip(self._BOARD.split(', '), r)) for r in rows]
        for r in out: r['result'] = json.loads(r['result']) if r['result'] else None
        return out

    def discord_set_base(self, key, mc_usd):
        self._q('UPDATE discord_posts SET mc_usd = ? WHERE key = ?', (mc_usd, key))

    def discord_long_peak(self, key, peak_usd, t):
        self._q('UPDATE discord_posts SET long_peak_usd = ?, long_peak_t = ? WHERE key = ?', (peak_usd, t, key))

    def eval_by_id(self, eval_id):
        r = self._q('SELECT * FROM evals WHERE id = ?', (eval_id,))
        return self._row(r[0]) if r else None

    def open_hot_calls(self, since):
        rows = self._q('''SELECT id, mint, entered_t, mc_sol, outcome, safe, data FROM hot_calls WHERE entered_t > ?
            AND (outcome IS NULL OR outcome NOT LIKE '%"final": true%')''', (since,))
        return [{'id': r[0], 'mint': r[1], 'entered_t': r[2], 'mc_sol': r[3], 'outcome': json.loads(r[4]) if r[4] else None,
                 'safe': bool(r[5]), 'data': json.loads(r[6]) if r[6] else {}} for r in rows]

    # shadow paper trading: one simulated trade per Hot board entry (results of every strategy)
    def add_shadow(self, mint, entered_t, safe, groups, results):
        self._q('INSERT OR IGNORE INTO shadow_trades (mint, entered_t, safe, groups, results) VALUES (?,?,?,?,?)',
                (mint, entered_t, int(bool(safe)), json.dumps(groups), json.dumps(results)))

    def shadow_trades(self, since):
        return [{'mint': r[0], 'entered_t': r[1], 'safe': bool(r[2]), 'groups': json.loads(r[3]), 'results': json.loads(r[4])}
                for r in self._q('SELECT mint, entered_t, safe, groups, results FROM shadow_trades WHERE entered_t > ? ORDER BY entered_t',
                                 (since,))]

    # 'Buying now' alerts: one per coin, the first time it crossed MC_ALERT_USD with safety passed
    def add_mc_alert(self, item) -> bool:
        with self.lock:
            cur = self.db.execute('INSERT OR IGNORE INTO mc_alerts (mint, t, mc_usd, data) VALUES (?,?,?,?)',
                                  (item['mint'], item['t'], item.get('mc_usd'), json.dumps(item, ensure_ascii=False)))
            return cur.rowcount > 0

    def mc_alert_exists(self, mint):
        return bool(self._q('SELECT 1 FROM mc_alerts WHERE mint = ?', (mint,)))

    def mc_alert_t(self, mint):
        r = self._q('SELECT t FROM mc_alerts WHERE mint = ?', (mint,))
        return r[0][0] if r else None

    def mc_alerts_since(self, since):
        return [json.loads(r[0]) for r in self._q('SELECT data FROM mc_alerts WHERE t > ? ORDER BY t', (since,))]

    # strategy lab: every strategy's simulated trade of one coin (lab.py)
    def add_lab(self, mint, created_t, data):
        self._q('INSERT OR IGNORE INTO lab_trades (mint, created_t, data) VALUES (?,?,?)', (mint, created_t, json.dumps(data, separators=(',', ':'))))

    def lab_trades(self, since):
        return [{'mint': r[0], 't': r[1], **json.loads(r[2])} for r in
                self._q('SELECT mint, created_t, data FROM lab_trades WHERE created_t > ? ORDER BY created_t', (since,))]

    # scanner paper trading: the owner's Terminal rules on every coin (scanner.py)
    def add_scan(self, mint, entry_t, groups, result):
        self._q('INSERT OR IGNORE INTO scan_trades (mint, entry_t, groups, result) VALUES (?,?,?,?)',
                (mint, entry_t, json.dumps(groups), json.dumps(result)))

    def scan_trades(self, since):
        return [{'mint': r[0], 'entry_t': r[1], 'groups': json.loads(r[2]), 'result': json.loads(r[3])}
                for r in self._q('SELECT mint, entry_t, groups, result FROM scan_trades WHERE entry_t > ? ORDER BY entry_t', (since,))]

    def set_hot_outcome(self, call_id, outcome):
        self._q('UPDATE hot_calls SET outcome = ? WHERE id = ?', (json.dumps(outcome), call_id))

    def hot_call(self, mint):
        """The token's first Hot board entry: {'safe', 'fails', 'entered_t'} or None."""
        rows = self._q('SELECT entered_t, safe, data FROM hot_calls WHERE mint = ?', (mint,))
        if not rows:
            return None
        r = rows[0]; d = json.loads(r[2] or '{}') if isinstance(r[2], str) else {}
        return {'entered_t': r[0], 'safe': bool(r[1]), 'fails': d.get('fails') or []}

    def hot_calls(self, since):
        rows = self._q('SELECT mint, symbol, entered_t, mc_sol, sol_usd, safe, tier, outcome FROM hot_calls WHERE entered_t > ? ORDER BY entered_t DESC', (since,))
        return [{'mint': r[0], 'symbol': r[1], 'entered_t': r[2], 'mc_sol': r[3], 'sol_usd': r[4], 'safe': bool(r[5]), 'tier': r[6],
                 'outcome': json.loads(r[7]) if r[7] else None} for r in rows]

    def latest_rated(self, mints):
        """mint -> {tier, score} of its latest rating, for the mints given."""
        mints = list(mints)
        if not mints:
            return {}
        rows = self._q(f"""SELECT mint, tier, score FROM evals WHERE id IN (SELECT MAX(id) FROM evals WHERE status = 'rated'
            AND mint IN ({','.join('?' * len(mints))}) GROUP BY mint)""", mints)
        return {m: {'tier': t, 'score': s} for m, t, s in rows}

    def last_rated_score(self, mint):
        r = self._q("SELECT score FROM evals WHERE mint = ? AND status = 'rated' ORDER BY id DESC LIMIT 1", (mint,))
        return r[0][0] if r else None

    def claude_usd(self, since):
        r = self._q("SELECT COUNT(*), COALESCE(SUM(json_extract(data, '$.claude.usd')), 0) FROM evals WHERE evaluated_t > ? AND json_extract(data, '$.claude.usd') IS NOT NULL", (since,))[0]
        return {'calls': r[0], 'usd': round(r[1], 4)}

    def history(self, mint):
        """(count, last evaluated_t, best tier alerted) for a mint."""
        r = self._q('SELECT COUNT(*), MAX(evaluated_t) FROM evals WHERE mint = ?', (mint,))[0]
        a = self._q('SELECT tier FROM evals WHERE mint = ? AND alerted = 1', (mint,))
        return r[0], r[1], [x[0] for x in a]

    def past_flag(self, mint, code):
        """The detail of the latest earlier eval of this mint that had `code` as a fail or a warning, or None."""
        for (data,) in self._q('SELECT data FROM evals WHERE mint = ? ORDER BY id DESC LIMIT 20', (mint,)):
            s = (json.loads(data or '{}') or {}).get('safety') or {}
            for x in (s.get('fails') or []) + (s.get('warnings') or []):
                if x.get('code') == code:
                    return x.get('detail') or code
        return None

    @staticmethod
    def _row(r):
        keys = ('id', 'mint', 'symbol', 'name', 'created_t', 'evaluated_t', 'status', 'tier', 'score', 'story_score',
                'engagement_score', 'safety_passed', 'alerted', 'data', 'outcome')
        d = dict(zip(keys, r)); d['data'] = json.loads(d['data'] or '{}'); d['outcome'] = json.loads(d['outcome']) if d['outcome'] else None
        d['safety_passed'] = bool(d['safety_passed']); d['alerted'] = bool(d['alerted'])
        return d

    def feed(self, tiers=None, include_unsafe=False, limit=100, since=None):
        sql, args = "SELECT * FROM evals WHERE status = 'rated'", []
        if not include_unsafe:
            sql += ' AND safety_passed = 1'
        if tiers:
            sql += f" AND tier IN ({','.join('?' * len(tiers))})"; args += list(tiers)
        if since:
            sql += ' AND evaluated_t > ?'; args.append(since)
        # latest evaluation per mint only
        sql += ' AND id IN (SELECT MAX(id) FROM evals GROUP BY mint) ORDER BY evaluated_t DESC LIMIT ?'; args.append(limit)
        return [self._row(r) for r in self._q(sql, args)]

    def token(self, mint):
        return [self._row(r) for r in self._q('SELECT * FROM evals WHERE mint = ? ORDER BY evaluated_t DESC', (mint,))]

    def search(self, q, limit=20):
        """Latest check of tokens whose ticker or name contains q."""
        like = '%' + q.replace('%', '').replace('_', '') + '%'
        return [self._row(r) for r in self._q('''SELECT * FROM evals WHERE (symbol LIKE ? OR name LIKE ?)
            AND id IN (SELECT MAX(id) FROM evals GROUP BY mint) ORDER BY evaluated_t DESC LIMIT ?''', (like, like, limit))]

    def open_outcomes(self, since):
        return [self._row(r) for r in self._q("SELECT * FROM evals WHERE status = 'rated' AND evaluated_t > ? AND (outcome IS NULL OR outcome NOT LIKE '%\"final\": true%')", (since,))]

    def recent_with_x(self, since):
        return [self._row(r) for r in self._q("SELECT * FROM evals WHERE evaluated_t > ? AND status IN ('rated', 'judge_failed', 'copy_skipped')", (since,))]

    def stats(self, since):
        rows = self._q("SELECT tier, safety_passed, alerted, outcome FROM evals WHERE status = 'rated' AND evaluated_t > ?", (since,))
        counts = self._q('SELECT status, COUNT(*) FROM evals WHERE evaluated_t > ? GROUP BY status', (since,))
        return rows, dict(counts)

    # subscriptions
    # an expired or disabled client's subscriptions are kept (renewing turns them back on) but get nothing meanwhile
    _LIVE = '(client_id IS NULL OR client_id IN (SELECT id FROM clients WHERE active = 1 AND expires_t > ?))'

    def add_push(self, endpoint, sub, min_tier, client_id=None):
        self._q('INSERT OR REPLACE INTO push_subs (endpoint, sub, min_tier, created_t, client_id) VALUES (?,?,?,?,?)',
                (endpoint, json.dumps(sub), min_tier, time.time(), client_id))

    def del_push(self, endpoint):
        self._q('DELETE FROM push_subs WHERE endpoint = ?', (endpoint,))

    def pushes(self):
        return [(e, json.loads(s), t) for e, s, t in self._q(f'SELECT endpoint, sub, min_tier FROM push_subs WHERE {self._LIVE}', (time.time(),))]

    def add_chat(self, chat_id, min_tier, client_id=None):
        old = self._q('SELECT client_id FROM tg_chats WHERE chat_id = ?', (str(chat_id),))
        if client_id is None and old:
            client_id = old[0][0]      # changing the tier keeps the chat's client
        self._q('INSERT OR REPLACE INTO tg_chats (chat_id, min_tier, created_t, client_id) VALUES (?,?,?,?)',
                (str(chat_id), min_tier, time.time(), client_id))

    def del_chat(self, chat_id):
        self._q('DELETE FROM tg_chats WHERE chat_id = ?', (str(chat_id),))

    def chats(self):
        return self._q(f'SELECT chat_id, min_tier FROM tg_chats WHERE {self._LIVE}', (time.time(),))

    def chat_info(self, chat_id):
        """(min_tier, client_id) of a chat, also when its client's access has ended; None if unknown."""
        r = self._q('SELECT min_tier, client_id FROM tg_chats WHERE chat_id = ?', (str(chat_id),))
        return tuple(r[0]) if r else None

    def client_chats(self, cid):
        return [r[0] for r in self._q('SELECT chat_id FROM tg_chats WHERE client_id = ?', (cid,))]

    # client access keys (see clients.py)
    _CL = 'id, name, key_hash, created_t, expires_t, active, last_seen_t, ips'

    def _client(self, r):
        d = dict(zip(('id', 'name', 'key_hash', 'created_t', 'expires_t', 'active', 'last_seen_t', 'ips'), r))
        d['active'] = bool(d['active']); d['ips'] = json.loads(d['ips'] or '{}')
        return d

    def add_client(self, name, key_hash, expires_t):
        with self.lock:
            return self.db.execute('INSERT INTO clients (name, key_hash, created_t, expires_t, active) VALUES (?,?,?,?,1)',
                                   (name.strip()[:60], key_hash, time.time(), expires_t)).lastrowid

    def client(self, cid):
        r = self._q(f'SELECT {self._CL} FROM clients WHERE id = ?', (cid,))
        return self._client(r[0]) if r else None

    def client_by_hash(self, key_hash):
        r = self._q(f'SELECT {self._CL} FROM clients WHERE key_hash = ?', (key_hash,))
        return self._client(r[0]) if r else None

    def clients(self):
        out = [self._client(r) for r in self._q(f'SELECT {self._CL} FROM clients ORDER BY id')]
        dev = dict(self._q('SELECT client_id, COUNT(*) FROM push_subs WHERE client_id IS NOT NULL GROUP BY client_id'))
        tg = dict(self._q('SELECT client_id, COUNT(*) FROM tg_chats WHERE client_id IS NOT NULL GROUP BY client_id'))
        for c in out:
            c['devices'] = dev.get(c['id'], 0); c['telegram_chats'] = tg.get(c['id'], 0)
        return out

    def extend_client(self, cid, seconds, now):
        c = self.client(cid); exp = max(c['expires_t'], now) + seconds
        self._q('UPDATE clients SET expires_t = ?, active = 1 WHERE id = ?', (exp, cid)); return exp

    def set_client_active(self, cid, active):
        self._q('UPDATE clients SET active = ? WHERE id = ?', (int(bool(active)), cid))

    def set_client_key(self, cid, key_hash):
        self._q('UPDATE clients SET key_hash = ? WHERE id = ?', (key_hash, cid))

    def client_seen(self, cid, now, ip):
        c = self.client(cid)
        if not c:
            return
        ips = c['ips']
        if ip:
            ips[ip] = now
            if len(ips) > 20:
                ips = dict(sorted(ips.items(), key=lambda kv: kv[1])[-20:])
        self._q('UPDATE clients SET last_seen_t = ?, ips = ? WHERE id = ?', (now, json.dumps(ips), cid))

    def get(self, k, default=None):
        r = self._q('SELECT v FROM kv WHERE k = ?', (k,))
        return r[0][0] if r else default

    def put(self, k, v):
        self._q('INSERT OR REPLACE INTO kv VALUES (?,?)', (k, str(v)))
