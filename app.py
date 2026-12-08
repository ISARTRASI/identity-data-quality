import argparse
import hmac
import json
import re
import secrets
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NEXT = {'submitted': {'in_review'}, 'in_review': {'approved', 'rejected'}, 'approved': set(), 'rejected': set()}
SCHEMA = """
CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY, fictional_key TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS applications(
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id),
    product TEXT NOT NULL CHECK(product IN ('demo_credit','demo_account')),
    status TEXT NOT NULL CHECK(status IN ('submitted','in_review','approved','rejected')),
    idem TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
    seq INTEGER PRIMARY KEY, application_id TEXT NOT NULL REFERENCES applications(id),
    old_status TEXT, status TEXT NOT NULL, actor TEXT NOT NULL,
    at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS events_app ON events(application_id,seq);
"""

class Problem(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code

@contextmanager
def db(path, write=False):
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    try:
        conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def get(conn, aid):
    row = conn.execute('SELECT a.id,c.fictional_key,a.product,a.status FROM applications a JOIN customers c ON c.id=a.customer_id WHERE a.id=?', (aid,)).fetchone()
    if row is None:
        raise Problem(404, 'not_found')
    return dict(row)

def create(path, body, key):
    if set(body) != {'fictional_key', 'product'} or not isinstance(body['fictional_key'], str) or len(body['fictional_key']) > 40:
        raise Problem(400, 'invalid_fields')
    normalized = unicodedata.normalize('NFKC', body['fictional_key']).strip()
    if not normalized.isascii():
        raise Problem(400, 'invalid_fictional_key_or_product')
    fake = re.sub(r'[ -]+', '', normalized.upper())
    product = body['product']
    if not re.fullmatch(r'FICTION[0-9]{4}', fake) or product not in ('demo_credit', 'demo_account'):
        raise Problem(400, 'invalid_fictional_key_or_product')
    if not re.fullmatch(r'[A-Za-z0-9._-]{8,80}', key or ''):
        raise Problem(400, 'invalid_idempotency_key')
    with db(path, True) as conn:
        old = conn.execute('SELECT id FROM applications WHERE idem=?', (key,)).fetchone()
        if old:
            application = get(conn, old['id'])
            if (application['fictional_key'], application['product']) != (fake, product):
                raise Problem(409, 'idempotency_conflict')
            return 200, application
        conn.execute('INSERT INTO customers VALUES(?,?) ON CONFLICT(fictional_key) DO NOTHING', (uuid.uuid4().hex, fake))
        cid = conn.execute('SELECT id FROM customers WHERE fictional_key=?', (fake,)).fetchone()[0]
        aid = uuid.uuid4().hex
        conn.execute('INSERT INTO applications VALUES(?,?,?,?,?)', (aid, cid, product, 'submitted', key))
        conn.execute("INSERT INTO events(application_id,old_status,status,actor) VALUES(?,NULL,'submitted','client')", (aid,))
        return 201, get(conn, aid)

def transition(path, aid, body):
    if set(body) != {'status'} or not isinstance(body['status'], str) or body['status'] not in NEXT:
        raise Problem(400, 'invalid_status')
    with db(path, True) as conn:
        application = get(conn, aid)
        current, new = application['status'], body['status']
        if new == current:
            return application
        if new not in NEXT[current]:
            raise Problem(409, 'transition_not_allowed')
        conn.execute('UPDATE applications SET status=? WHERE id=?', (new, aid))
        conn.execute("INSERT INTO events(application_id,old_status,status,actor) VALUES(?,?,?,'operator')", (aid, current, new))
        return get(conn, aid)

def metrics(conn):
    totals = dict(conn.execute("""WITH rollup AS (
        SELECT c.id, COUNT(a.id) n FROM customers c LEFT JOIN applications a ON a.customer_id=c.id GROUP BY c.id
    ) SELECT COUNT(*) customers, COALESCE(SUM(n),0) applications,
        COALESCE(SUM(CASE WHEN n>1 THEN 1 ELSE 0 END),0) repeat_customers FROM rollup""").fetchone())
    totals.update(dict(conn.execute("""WITH last AS (
        SELECT application_id,MAX(seq) seq FROM events GROUP BY application_id
    ) SELECT COUNT(*) missing_or_mismatched_history FROM applications a LEFT JOIN last l ON l.application_id=a.id
        LEFT JOIN events e ON e.seq=l.seq WHERE e.seq IS NULL OR a.status<>e.status""").fetchone()))
    return totals

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass
    def body(self):
        if self.headers.get('Content-Type','').split(';')[0].strip().lower() != 'application/json':
            raise Problem(415, 'expected_json')
        try:
            n = int(self.headers.get('Content-Length', 0))
            if not 0 < n <= 2048:
                raise ValueError()
            value = json.loads(self.rfile.read(n).decode('utf-8'))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except ValueError:
            raise Problem(400, 'invalid_json_or_length') from None
    def operator(self):
        if not hmac.compare_digest(self.headers.get('Authorization','').encode(), ('Bearer '+self.server.token).encode()):
            raise Problem(403, 'operator_required')
    def route(self, method):
        path, file = self.path, self.server.db_path
        if method == 'GET' and path == '/health':
            return 200, {'ok': True}
        if method == 'POST' and path == '/applications':
            return create(file, self.body(), self.headers.get('Idempotency-Key'))
        if method == 'GET' and path == '/metrics':
            self.operator()
            with db(file) as conn:
                return 200, metrics(conn)
        match = re.fullmatch(r'/applications/([a-f0-9]{32})(?:/(history|status))?', path)
        if match:
            self.operator()
            aid, suffix = match.groups()
            if method == 'PATCH' and suffix == 'status':
                return 200, transition(file, aid, self.body())
            if method == 'GET' and suffix in (None, 'history'):
                with db(file) as conn:
                    value = get(conn, aid)
                    if suffix == 'history':
                        value = [dict(e) for e in conn.execute('SELECT seq,old_status,status,actor,at FROM events WHERE application_id=? ORDER BY seq', (aid,))]
                    return 200, value
        return 404, {'error': 'not_found'}
    def respond(self, method):
        try:
            status, value = self.route(method)
        except Problem as error:
            status, value = error.status, {'error': error.code}
        except sqlite3.Error:
            status, value = 503, {'error': 'storage_unavailable'}
        encoded = json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(encoded)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(encoded)
    def do_GET(self): self.respond('GET')
    def do_POST(self): self.respond('POST')
    def do_PATCH(self): self.respond('PATCH')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--db', default='fictional_demo.sqlite')
    parser.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    with sqlite3.connect(args.db) as conn:
        conn.executescript(SCHEMA)
    with ThreadingHTTPServer(('127.0.0.1',args.port), Handler) as server:
        server.db_path = args.db
        server.token = secrets.token_urlsafe(24)
        print(f'PORT={server.server_port}', flush=True)
        print(f'DEMO_OPERATOR_TOKEN={server.token}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__ == '__main__':
    main()
