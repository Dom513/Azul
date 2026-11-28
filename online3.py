"""online3.py - networking for AzuGo online multiplayer (no pygame; testable on its own).

Firebase Realtime Database over plain REST (http.client, one kept-alive connection per host) from one background thread, Anonymous Auth, shared seed +
move log, random-room index for matchmaking, one-time start record.

Streaming: while seated in a room the session reads it through a Server-Sent-Events stream of rooms/{code}
(StreamConnection, its own daemon thread, which only appends to a deque). The worker drains the deque, applies
put/patch events to a local mirror of the room (apply_event; every list is normalised to a dict) and turns the
mirror into the same view dict the poll reader builds, so _process emits the same events either way. All writes
and every decision that needs fresh truth stay REST (heartbeat, start record, moves, chat, matchmaking, leaving,
clean-up, online count). Per room, STREAM_FAILS_BEFORE_FALLBACK server refusals (or a `cancel`) fall back to
the old polling, which stays in the code. Streams reconnect with STREAM_BACKOFF; a reconnect's first snapshot
replaces the mirror and the dedupe state (last_seq, presence_seen, chat_seen, left_seen) stops repeat events.
connected (stream mode) = snapshot received, an event (keep-alive included) within STREAM_STALE, and no failing
REST write. Set STREAMING = False to poll only. Backends without stream_url (test fakes) always poll.

Public API (what multiplayer3.py uses):
  session            module-level Session (survives scene changes)
    attributes       code, seat, players, seed, seats {seat: name}, connected,
                     started, found, is_host, can_start, seconds_left
    create_room(name)        join_room(code, name)   quick_match(name)   leave()
    rematch(name)  (finished private game: same players meet in a new room)   is_random
    send_chat(index)   quick chat: one slot per seat at rooms/{code}/chat/{seat} = {i, t}; others get
                       {"type": "chat", "seat", "i"} (messages already there when you join are skipped)
    players_online (int or None)   refresh_players_online()   count of phones in a room or searching
    touch_menu() / touch_app()   call every frame: online menus / the whole app count as being online
    start_game()             send_move(seq, f, c, t, seat=None)   resume()   poll_events() -> list of dicts
    reconnect_stream()       restart the room stream (call when the app returns to the foreground)
    (seat = game seat to play FOR, used when a turn times out and another phone writes the move)
    events: {"type": "searching"|"joined"|"seats"|"started"|"noplayers"|"error"|"left"|"presence"|"move", ...}
      joined {code} | started {players, seats} | error {message} | left {seat} | presence {seat}
      | move {seq, seat, f, c, t}
  PROTOCOL, CODE_ALPHABET, make_code(), normalise_code(text)
  configure(database_url, api_key)   or put them in firebase_config.json next to gamestate.json:
      {"database_url": "https://xxxx-default-rtdb.firebaseio.com", "api_key": "AIza..."}

Testable pieces:
  Session(backend, clock, rng, threaded=False).step()   drive the session by hand
  Matchmaker      search / claim / create / merge logic, independent of threads
  FirebaseBackend real REST backend  (FakeStore + FakeBackend, the in-memory test backend, are in test_online3.py)
  create_room_on, join_existing, leave_room_on, abandon_lone_room, write_start, present_seats_for
    plain functions over a backend

Backend interface (all synchronous, raise BackendError on network trouble):
  uid, now_ms(), get(path, start_at=None), put(path, value), put_if_absent(path, value) -> bool,
  patch(path, dict), delete(path)
  optional (streaming): stream_url(path), ctx (ssl context), id_token (set to None to force a token refresh)

Database layout:
  rooms/{CODE}/meta      {createdAt, players: 4, seed, protocol, random, hostUid}
  rooms/{CODE}/seats/{n} {uid, name}
  rooms/{CODE}/presence/{n}  server timestamp, heartbeat ~10 s
  rooms/{CODE}/start     {players: k, seats: [1,2,...]}   create-only, one-time, fixes final size
  rooms/{CODE}/moves/m0001   {seat, f, c, t}     create-only
  rooms/{CODE}/left/{n}  true
  openRooms/random/{CODE}   {createdAt, updatedAt, hostUid}   random-match index (private rooms never listed)

Clean-up (no server, no janitor): every phone that is online (menu, lobby, search; not in a game) runs clean_up() about every
CLEAN_EVERY..2x seconds, the first one CLEAN_EVERY after it becomes active. It deletes dead rooms (room_is_dead: no meta, or older than ROOM_DEAD_MS with no seat seen
for that long), stale openRooms/random entries and stale online/ entries. Rooms are found with a shallow read of
rooms/, so rooms made by old app versions are cleaned too. Needs the rooms/ read rule and the rooms/$code delete rule
in Firebase_rules; without them the sweep just fails harmlessly. The data layout is unchanged (old apps still interoperate).

Protocol version 2: old app versions see "Please update the app".
"""

import collections
import http.client
import json
import logging
import random
import socket
import ssl
import threading
import time
import urllib.parse
import os
from email.utils import parsedate_to_datetime

PROTOCOL = 2
CAPACITY = 4              # every room is created with capacity 4; the final size is fixed by `start`
CODE_LENGTH = 5
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # 31 characters, no 0/O/1/I/L

SERVER_TIME = {".sv": "timestamp"}
HEARTBEAT = 10.0          # seconds between presence / index refreshes
SEARCH_POLL = 4.0         # seconds between matchmaking checks
RANDOM_TIMEOUT = 30.0     # random-room countdown
JOIN_MIN_LEFT = 5.0       # skip random rooms with less than this many seconds left on the clock
PRESENT_FRESH_MS = 25_000 # seats with presence older than this are ghosts at start time
INDEX_FRESH_MS = 60_000   # index entries not refreshed for this long are ignored
INDEX_STALE_MS = 120_000  # ...and may be deleted by anyone
STATUS_EVERY = 3          # seats/presence/left/start are read every Nth poll once the room is full
POLL_FAST, POLL_SLOW, POLL_LOBBY = 1.0, 3.0, 3.0
ONLINE_BEAT = 30.0        # seconds between refreshes of my entry in online/ (while in a room or searching)
ONLINE_FRESH_MS = 100_000 # entries older than this are not counted as "players online"
ROOM_DEAD_MS = 120_000    # dead room: meta older than this and no seat seen for this long (same number as the database rule)
CLEAN_EVERY = 600.0       # a phone sweeps every CLEAN_EVERY..2x CLEAN_EVERY seconds
CLEAN_ROOMS = 3           # rooms checked per sweep, picked at random so phones share a big backlog
STREAMING = True          # in-room reads use a Server-Sent-Events stream of rooms/{code}; False = polling only
STREAM_TIMEOUT = 45       # socket read timeout of a stream (Firebase sends a keep-alive about every 30 s)
STREAM_STALE = 45         # no event (keep-alive included) for this long: the connection counts as down
STREAM_BACKOFF = (1, 2, 4, 8)     # seconds before reconnecting after 1, 2, 3, 4+ failures in a row
STREAM_FAILS_BEFORE_FALLBACK = 3  # server refusals in a row without a snapshot: this room polls instead
STREAM_CHAT_MAX_AGE_MS = 10_000   # stream mode: chat older than this is not shown (sent while I was offline)
FIRST_SNAPSHOT_WAIT = 8   # seconds a new stream may take to deliver its first snapshot
STREAM_STABLE = 30        # a stream must live this long to count as healthy (shorter = flapping, counted as refused)
STREAM_RETRY = 120        # a room that fell back to polling tries streaming again after this many seconds


CONFIG_FILE = "firebase_config.json"
AUTH_FILE = os.path.join(os.environ["ANDROID_PRIVATE"], "firebase_auth.json") if "ANDROID_PRIVATE" in os.environ else "firebase_auth.json"
DATABASE_URL = ""
API_KEY = ""

log = logging.getLogger("azugo")


class BackendError(Exception):
    def __init__(self, message, status=None, transient=False):
        super().__init__(message)
        self.status = status
        self.transient = transient


class RoomError(Exception):
    """A room cannot be joined (not found, full, wrong version, already started). The message is shown to the player."""


class ConfigError(Exception):
    pass


# =====================================================================
# SMALL HELPERS
# =====================================================================

def make_code(rng=None):
    rng = rng or random.SystemRandom()
    return "".join(rng.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def rematch_code(code):
    """The room every phone of a finished private game moves to: the same input gives the same code everywhere."""
    return make_code(random.Random(f"rematch:{code}"))


def normalise_code(text):
    """Uppercase, keep only CODE_ALPHABET chars (drops spaces and any other stray characters),
    truncate to CODE_LENGTH. So 'abc12', 'ABC12' and 'aBc12' all resolve to the same room."""
    return "".join(ch for ch in str(text).upper() if ch in CODE_ALPHABET)[:CODE_LENGTH]


def move_key(seq):
    return f"m{seq:04d}"


def as_children(value):
    """Firebase returns arrays for dense integer keys (seats 1..3 -> [null, a, b, c]); always give a dict."""
    if isinstance(value, list):
        return {str(i): v for i, v in enumerate(value) if v is not None}
    return value if isinstance(value, dict) else {}


def normalise(value):
    """Every list becomes a dict with string keys, nulls and empty containers are dropped (Firebase returns
    [null, a, b, c] for seats 1..3 and never stores an empty node). The mirror only ever holds this form."""
    if isinstance(value, list):
        value = {str(i): v for i, v in enumerate(value)}
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            child = normalise(child)
            if child is not None:
                out[str(key)] = child
        return out or None
    return value


def sse_events(lines):
    """Server-Sent-Events parser: yields (event, data) per blank-line-terminated block from an iterable of
    byte lines. Several data: lines are joined with newlines; comment lines are ignored."""
    event, data = None, []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if event is not None or data:
                yield event, "\n".join(data)
            event, data = None, []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            text = line[5:]
            data.append(text[1:] if text.startswith(" ") else text)


def apply_event(mirror, event, data):
    """Apply a stream event ({path, data}) to the mirror and return it (a root put returns a new dict).
    put sets or (null) deletes the node at path; patch merges children (null deletes). Deleting prunes parents
    left empty, as Firebase does, so an absent record is absent here too (never an empty dict)."""
    path = [p for p in str(data.get("path", "/")).split("/") if p]
    value = data.get("data")
    if event == "patch":
        if isinstance(value, dict):
            for key, child in value.items():
                mirror = apply_event(mirror, "put", {"path": "/".join(path + [str(key)]), "data": child})
        return mirror
    value = normalise(value)
    if not path:
        return value if isinstance(value, dict) else {}
    chain = [mirror]  # chain[i] = the node at path[:i]
    for part in path[:-1]:
        child = chain[-1].get(part)
        if not isinstance(child, dict):
            if value is None:
                return mirror
            child = chain[-1][part] = {}
        chain.append(child)
    if value is not None:
        chain[-1][path[-1]] = value
        return mirror
    chain[-1].pop(path[-1], None)
    for i in range(len(path) - 1, 0, -1):
        if chain[i]:
            break
        chain[i - 1].pop(path[i - 1], None)
    return mirror


def start_from_mirror(start):
    """The start record's seats list is a list in the poll view and a dict in the mirror: give it back as a list."""
    if isinstance(start, dict) and isinstance(start.get("seats"), dict):
        seats = start["seats"]
        return dict(start, seats=[seats[k] for k in sorted(seats, key=lambda k: int(k) if k.isdigit() else 0)])
    return start


def seats_to_names(seats):
    names = {}
    for key, value in seats.items():
        if isinstance(value, dict) and str(key).isdigit():
            names[int(key)] = str(value.get("name", "?"))
    return names


def seats_to_order(seats, first_seen=None):
    """Real seat numbers in join order: each seat record carries the server time `t` it was claimed at.
    Records from older apps have no `t`: they use the time this phone first saw the seat (first_seen, a
    {seat key: ms} dict; seats already there when I joined are 0 = earliest), then the seat number.
    shortcut: phones may disagree slightly on old-app joiners' order, goes away once old apps are gone."""
    first_seen = first_seen or {}
    def key(item):
        t = item[1].get("t")
        return (t if isinstance(t, (int, float)) else first_seen.get(item[0], 0), int(item[0]))
    return [int(k) for k, _ in sorted(((k, v) for k, v in seats.items() if isinstance(v, dict) and str(k).isdigit()),
                                      key=key)]


def configure(database_url, api_key):
    global DATABASE_URL, API_KEY
    DATABASE_URL, API_KEY = database_url, api_key


def load_config():
    url, key = DATABASE_URL, API_KEY
    if not (url and key):
        try:
            with open(CONFIG_FILE, "r") as f:
                data = json.load(f)
            url, key = data["database_url"], data["api_key"]
        except (OSError, ValueError, KeyError, TypeError):
            raise ConfigError("Online play is not set up (firebase_config.json is missing)")
    return url.rstrip("/"), key


# =====================================================================
# BACKENDS
# =====================================================================

class FirebaseBackend:
    """Realtime Database REST + Anonymous Auth. Not thread-safe: use from the session's worker only."""

    def __init__(self, database_url, api_key, auth_file=AUTH_FILE, timeout=10):
        self.db = database_url.rstrip("/")
        self.key = api_key
        self.auth_file = auth_file
        self.timeout = timeout
        self.id_token = None
        self.refresh_token = None
        self.expires_at = 0.0
        self._uid = None
        self.offset_ms = 0.0
        self.ctx = self._ssl_context()
        self._conns = {}  # host -> kept-alive HTTPSConnection
        self._load_auth()

    @staticmethod
    def _ssl_context():
        try:
            import certifi  # the usual fix for certificate errors in Android builds
            return ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            return ssl.create_default_context()

    # ---- auth ----

    def _load_auth(self):
        try:
            with open(self.auth_file, "r") as f:
                data = json.load(f)
            self.refresh_token, self._uid = data["refreshToken"], data["uid"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _save_auth(self):
        try:
            with open(self.auth_file, "w") as f:
                json.dump({"refreshToken": self.refresh_token, "uid": self._uid}, f)
        except OSError:
            log.warning("could not save %s", self.auth_file)

    def _store_auth(self, id_token, refresh_token, expires_in, uid):
        self.id_token, self.refresh_token, self._uid = id_token, refresh_token, uid
        self.expires_at = time.time() + int(expires_in)
        self._save_auth()

    def _sign_up(self):
        status, raw = self._http("POST", f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={self.key}",
                                 json.dumps({"returnSecureToken": True}), {"Content-Type": "application/json"})
        if status != 200:
            raise BackendError(f"sign-in failed ({status})", status)
        d = json.loads(raw)
        self._store_auth(d["idToken"], d["refreshToken"], d["expiresIn"], d["localId"])

    def _refresh(self):
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self.refresh_token})
        status, raw = self._http("POST", f"https://securetoken.googleapis.com/v1/token?key={self.key}", body,
                                 {"Content-Type": "application/x-www-form-urlencoded"})
        if status != 200:
            self.refresh_token = None
            return self._sign_up()
        d = json.loads(raw)
        self._store_auth(d["id_token"], d["refresh_token"], d["expires_in"], d["user_id"])

    def ensure_auth(self):
        if self.id_token and time.time() < self.expires_at - 60:
            return
        if self.refresh_token:
            self._refresh()
        else:
            self._sign_up()

    @property
    def uid(self):
        self.ensure_auth()
        return self._uid

    # ---- http ----

    def _note_date(self, header):
        if header:
            try:
                self.offset_ms = parsedate_to_datetime(header).timestamp() * 1000 - time.time() * 1000
            except (TypeError, ValueError):
                pass

    def _http(self, method, url, body=None, headers=None):
        data = body.encode() if isinstance(body, str) else body
        parts = urllib.parse.urlsplit(url)
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        for attempt in (0, 1):  # a kept-alive connection the server closed fails once: reconnect and retry
            conn = self._conns.get(parts.netloc)
            if conn is None:
                conn = self._conns[parts.netloc] = http.client.HTTPSConnection(parts.netloc, timeout=self.timeout,
                                                                               context=self.ctx)
            try:
                conn.request(method, target, body=data, headers=headers or {})
                response = conn.getresponse()
                raw = response.read()
            except (http.client.HTTPException, OSError, ValueError) as e:
                conn.close()
                self._conns.pop(parts.netloc, None)
                if attempt:
                    raise BackendError(f"network error: {e}", transient=True)
                continue
            self._note_date(response.getheader("Date"))
            return response.status, raw

    def _db(self, method, path, body=None, params=None, headers=None, retry=True):
        self.ensure_auth()
        query = dict(params or {})
        query["auth"] = self.id_token
        url = f"{self.db}/{path}.json?{urllib.parse.urlencode(query)}"
        status, raw = self._http(method, url, None if body is None else json.dumps(body), headers)
        if status == 401 and retry:  # expired token (or rules denial): refresh once and retry
            self.id_token = None
            return self._db(method, path, body, params, headers, retry=False)
        return status, raw

    def now_ms(self):
        return int(time.time() * 1000 + self.offset_ms)

    def stream_url(self, path):
        """URL of a Server-Sent-Events stream of `path` with a fresh token (worker thread: it may refresh)."""
        self.ensure_auth()
        return f"{self.db}/{path}.json?{urllib.parse.urlencode({'auth': self.id_token})}"

    # ---- data ----

    def get(self, path, start_at=None, order_by="$key", end_at=None, shallow=False):
        params = {"shallow": "true"} if shallow else {}  # shallow: child keys only, no data
        if start_at is not None or end_at is not None:
            params["orderBy"] = json.dumps(order_by)
            if start_at is not None:
                params["startAt"] = json.dumps(start_at)
            if end_at is not None:
                params["endAt"] = json.dumps(end_at)
        status, raw = self._db("GET", path, params=params)
        if status != 200:
            raise BackendError(f"GET {path} failed ({status})", status)
        return json.loads(raw) if raw else None

    def put(self, path, value):
        status, raw = self._db("PUT", path, value)
        if status != 200:
            raise BackendError(f"PUT {path} failed ({status})", status)
        return json.loads(raw) if raw else None

    def put_if_absent(self, path, value):
        status, raw = self._db("PUT", path, value, headers={"if-match": "null_etag"})
        if status == 200:
            return True
        if status == 412:
            return False
        raise BackendError(f"conditional PUT {path} failed ({status})", status)

    def patch(self, path, value):
        status, raw = self._db("PATCH", path, value)
        if status != 200:
            raise BackendError(f"PATCH {path} failed ({status})", status)

    def delete(self, path):
        status, raw = self._db("DELETE", path)
        if status != 200:
            raise BackendError(f"DELETE {path} failed ({status})", status)


def make_firebase_backend():
    url, key = load_config()
    return FirebaseBackend(url, key)


class StreamConnection:
    """One Server-Sent-Events connection on its own daemon thread. It does no auth and touches no session state:
    it only appends (generation, kind, payload) to `sink` and sets `wake`. kind: put | patch (payload {path, data})
    | keep-alive | cancel | auth_revoked | dead (read timeout) | eof | error (payload: HTTP status or message).
    The worker stops it with close() (flag + socket shutdown) and ignores items of an old generation."""

    def __init__(self, url, gen, sink, wake, ssl_context, timeout=STREAM_TIMEOUT):
        self.url, self.gen, self.sink, self.wake = url, gen, sink, wake
        self.ctx, self.timeout = ssl_context, timeout
        self.stop = False
        self.conn = None
        threading.Thread(target=self._run, name="azugo-stream", daemon=True).start()

    def _push(self, kind, payload=None):
        if not self.stop:
            self.sink.append((self.gen, kind, payload))
            self.wake.set()

    def close(self):
        self.stop = True
        conn = self.conn
        if conn is not None:
            try:
                if conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_RDWR)  # wakes a blocked read; close() alone may not
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass

    def _open(self):
        """Connect, following up to 3 redirects (http.client does not). Returns the response."""
        url = self.url
        for _ in range(4):
            parts = urllib.parse.urlsplit(url)
            self.conn = http.client.HTTPSConnection(parts.netloc, timeout=self.timeout, context=self.ctx)
            target = parts.path + (f"?{parts.query}" if parts.query else "")
            self.conn.request("GET", target, headers={"Accept": "text/event-stream", "Cache-Control": "no-cache"})
            response = self.conn.getresponse()
            location = response.getheader("Location")
            if response.status in (307, 308) and location:
                url = location
                self.conn.close()
                continue
            return response
        return response

    def _run(self):
        try:
            response = self._open()
            if response.status != 200:
                self._push("error", response.status)
                return
            for event, data in sse_events(iter(response.readline, b"")):
                if self.stop:
                    return
                if event in ("put", "patch"):
                    try:
                        payload = json.loads(data)
                    except ValueError:
                        continue
                    if isinstance(payload, dict):
                        self._push(event, payload)
                elif event in ("keep-alive", "cancel", "auth_revoked"):
                    self._push(event)
            self._push("eof")
        except (socket.timeout, TimeoutError):
            self._push("dead")
        except Exception as e:  # noqa: BLE001 - whatever happens, the worker is told and reconnects
            self._push("dead" if "timed out" in str(e) else "error", None if "timed out" in str(e) else str(e))
        finally:
            try:
                self.conn.close()
            except Exception:  # noqa: BLE001
                pass


# =====================================================================
# ROOM OPERATIONS (plain functions over a backend)
# =====================================================================

class RoomState:
    """Everything the session knows about the room it is seated in."""

    def __init__(self, code, seat, meta, seats, order=None):
        self.code = code
        self.seat = seat                      # my real seat (1..4); never remapped
        self.capacity = int(meta.get("players", CAPACITY))
        self.seed = meta["seed"]
        self.random = bool(meta.get("random"))
        self.created_at_ms = meta.get("createdAt")
        if isinstance(self.created_at_ms, dict):  # SERVER_TIME placeholder (FakeStore before resolve)
            self.created_at_ms = None
        self.seats = seats                    # {real_seat: name}
        self.order = order or sorted(seats)   # real seats in join order: lobby rows, host, game seat order
        self.first_seen = {}                  # old-app seats (no join time): when this phone first saw them
        self.indexed = self.random and len(seats) < self.capacity
        self.epoch = 0
        self.last_seq = 0
        self.presence_seen = {}
        self.chat_seen = None                 # {real seat: last chat stamp seen}; None until the first poll
        self.left_seen = set()
        self.connected = True
        self.poll_fails = 0
        self.send_fails = 0
        self.send_retry = 0.0
        self.polls = 0
        self.next_poll = 0.0
        self.next_hb = 0.0
        self.last_activity = 0.0
        self.last_hb = None                   # clock() time of my last successful heartbeat (for the debug logs)
        # streaming (see Session._drain_stream): the mirror is only touched by the worker thread
        self.mirror = {}
        self.mirror_ready = False             # False until the first snapshot of the current connection
        self.mirror_dirty = False             # changed since the last _process
        self.last_rx = 0.0                    # monotonic time of the last stream event, keep-alive included
        self.use_poll = False                 # this room fell back to polling
        self.stream_fails = 0                 # failures in a row without a snapshot (reconnect backoff)
        self.stream_rejects = 0               # ...of which the server refused (fallback counter)
        self.stream_since = 0.0               # clock() time of this connection's snapshot
        self.stream_retry = 0.0               # clock() time at which a polling room tries streaming again
        self.rest_fails = 0                   # consecutive failures of the REST calls still made in stream mode

    @property
    def full(self):
        return len(self.seats) >= self.capacity


def unlist(backend, code):
    """Remove a room from the random-match index. A failure is harmless: stale entries expire anyway."""
    try:
        backend.delete(f"openRooms/random/{code}")
    except BackendError:
        pass


def room_is_dead(backend, code):
    """Same test as the database rule that lets anyone delete a room: no meta, or created long ago and no seat's
    presence is fresh (apps killed, phones off)."""
    meta = backend.get(f"rooms/{code}/meta")
    if not isinstance(meta, dict):
        return True
    now_ms = backend.now_ms()
    created = meta.get("createdAt")
    if not isinstance(created, (int, float)) or now_ms - created <= ROOM_DEAD_MS:
        return False
    stamps = as_children(backend.get(f"rooms/{code}/presence")).values()
    return not any(isinstance(s, (int, float)) and now_ms - s <= ROOM_DEAD_MS for s in stamps)


def purge_room(backend, code):
    """Delete a dead room (whole node) and its index entry. A failure is harmless."""
    try:
        if room_is_dead(backend, code):
            backend.delete(f"rooms/{code}")
            unlist(backend, code)
    except BackendError:
        pass


def purge_stale_online(backend, limit=20):
    """Delete online/ entries not refreshed for ONLINE_FRESH_MS (the same ones count_online ignores)."""
    cutoff = backend.now_ms() - ONLINE_FRESH_MS - 5000  # margin: the server's clock must agree it is stale
    stale = as_children(backend.get("online", end_at=cutoff, order_by="t"))
    if stale:
        try:  # one multi-path delete; if someone refreshed meanwhile it is refused whole and retried next sweep
            backend.patch("online", {uid: None for uid in list(stale)[:limit]})
        except BackendError:
            pass


def read_index(backend):
    """Fresh random rooms as sorted (createdAt, code, entry); stale entries (and their dead rooms) are cleaned up."""
    raw = as_children(backend.get("openRooms/random"))
    now_ms = backend.now_ms()
    found = []
    for code, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        created, updated = entry.get("createdAt"), entry.get("updatedAt")
        if not isinstance(created, (int, float)) or not isinstance(updated, (int, float)):
            continue
        age = now_ms - updated
        if age > INDEX_STALE_MS:
            unlist(backend, code)
            purge_room(backend, code)
        elif age <= INDEX_FRESH_MS:
            found.append((created, code, entry))
    found.sort(key=lambda item: (item[0], item[1]))
    return found


def clean_up(backend, my_code=None, limit=CLEAN_ROOMS):
    """The janitor, run silently by any online phone: stale online/ entries, stale index entries, and a random
    sample of rooms (found by a shallow read, so old-version rooms too) of which the dead ones are deleted."""
    purge_stale_online(backend)
    read_index(backend)
    codes = [c for c in as_children(backend.get("rooms", shallow=True)) if c != my_code]
    for code in random.sample(codes, min(limit, len(codes))):
        purge_room(backend, code)


def seat_gone(stamp, now_ms):
    """Presence stamp gone stale = a ghost (app killed). No stamp yet = just joined, so still counted."""
    return isinstance(stamp, (int, float)) and now_ms - stamp > PRESENT_FRESH_MS


def count_online(backend):
    """Everyone in online mode (in a room or searching) with a fresh entry in online/, plus me: I may be
    on the menu with no entry of my own, so my entry is skipped and I am always counted once."""
    cutoff = backend.now_ms() - ONLINE_FRESH_MS
    raw = as_children(backend.get("online", start_at=cutoff, order_by="t"))
    me = backend.uid
    return sum(1 for k, v in raw.items() if k != me
                   and isinstance(v, dict) and isinstance(v.get("t"), (int, float)) and v["t"] >= cutoff)


def free_seat(backend, code, seat):
    backend.delete(f"rooms/{code}/presence/{seat}")
    backend.delete(f"rooms/{code}/seats/{seat}")


def create_room_on(backend, name, is_random, rng=None, draft=None):
    """Create a room (capacity always 4) and take seat 1. A random room is added to the open-rooms index.
    `draft` (a dict kept by the caller) makes a retry after a lost reply reuse the same code and seed instead of
    creating a second, orphaned room."""
    rng = rng or random.SystemRandom()
    draft = draft if draft is not None else {}
    uid = backend.uid
    seed = draft.setdefault("seed", rng.randrange(1, 2 ** 32))
    meta = {"createdAt": SERVER_TIME, "players": CAPACITY, "seed": seed, "protocol": PROTOCOL,
            "random": bool(is_random), "hostUid": uid}
    for _ in range(8):
        code = draft.setdefault("code", make_code(rng))
        if backend.put_if_absent(f"rooms/{code}/meta", meta):
            break
        existing = backend.get(f"rooms/{code}/meta")
        if isinstance(existing, dict) and existing.get("hostUid") == uid and existing.get("seed") == seed:
            break  # our own earlier attempt
        del draft["code"]  # somebody else's room: pick another code
    else:
        raise BackendError("could not find a free room code")
    if not backend.put_if_absent(f"rooms/{code}/seats/1", {"uid": uid, "name": name, "t": SERVER_TIME}):
        existing = backend.get(f"rooms/{code}/seats/1")
        if not (isinstance(existing, dict) and existing.get("uid") == uid):
            raise BackendError("could not take seat 1")
    if is_random:
        backend.put(f"openRooms/random/{code}",
                    {"createdAt": SERVER_TIME, "updatedAt": SERVER_TIME, "hostUid": uid})
    return RoomState(code, 1, dict(meta, seed=seed), {1: name})


def rematch_on(backend, code, seed, name):
    """Join the rematch room `code`, creating it first if no teammate has (phones racing: the loser just joins)."""
    meta = {"createdAt": SERVER_TIME, "players": CAPACITY, "seed": seed, "protocol": PROTOCOL,
            "random": False, "hostUid": backend.uid}
    backend.put_if_absent(f"rooms/{code}/meta", meta)  # False = a teammate created it first
    return join_existing(backend, code, name)


def join_existing(backend, code, name):
    """Claim the lowest free seat of a room (or the seat we already hold). Raises RoomError."""
    meta = backend.get(f"rooms/{code}/meta")
    if not isinstance(meta, dict):
        raise RoomError("Room not found")
    if meta.get("protocol") != PROTOCOL:
        raise RoomError("Please update the app to join this room")
    start = backend.get(f"rooms/{code}/start")
    if isinstance(start, dict):
        raise RoomError("Game already started")
    seats = as_children(backend.get(f"rooms/{code}/seats"))
    uid = backend.uid
    seat = next((int(k) for k, v in seats.items() if isinstance(v, dict) and v.get("uid") == uid), None)
    if seat is None:
        for s in range(1, CAPACITY + 1):  # always the lowest free seat
            if str(s) in seats:
                continue
            if backend.put_if_absent(f"rooms/{code}/seats/{s}", {"uid": uid, "name": name, "t": SERVER_TIME}):
                seat = s
                seats[str(s)] = {"uid": uid, "name": name, "t": float("inf")}  # newest, until the next poll reads the real time
                break
    if seat is None:
        raise RoomError("Room is full")
    seats.setdefault(str(seat), {"uid": uid, "name": name, "t": float("inf")})
    room = RoomState(code, seat, meta, seats_to_names(seats), seats_to_order(seats))
    room.first_seen = {k: 0 for k, v in seats.items() if isinstance(v, dict) and not isinstance(v.get("t"), (int, float))}
    if room.random and room.full:  # whoever takes the last seat removes the index entry
        unlist(backend, code)
        room.indexed = False
    return room


def present_seats_for(backend, room):
    """Real seat numbers (1..4) with a fresh presence stamp, in join order. Always includes the caller."""
    presence = as_children(backend.get(f"rooms/{room.code}/presence"))
    now_ms = backend.now_ms()
    seats = []
    for key, stamp in presence.items():
        seat = int(key) if str(key).isdigit() else None
        if seat is None:
            continue
        if isinstance(stamp, (int, float)) and now_ms - stamp <= PRESENT_FRESH_MS:
            seats.append(seat)
    if room.seat not in seats:
        seats.append(room.seat)  # I'm obviously present
    return sorted(seats, key=lambda s: (room.order.index(s) if s in room.order else len(room.order), s))


def write_start(backend, room):
    """Write the one-time start record with the currently present seats.
    Returns the start dict (ours or another phone's) if one exists / was written, or None if there are
    fewer than 2 present seats (no game can start)."""
    path = f"rooms/{room.code}/start"
    existing = backend.get(path)
    if isinstance(existing, dict):
        return existing
    seats = present_seats_for(backend, room)
    if len(seats) < 2:
        return None
    start = {"players": len(seats), "seats": seats}
    if backend.put_if_absent(path, start):
        return start
    return backend.get(path)  # raced: read the winner's start


def abandon_lone_room(backend, room):
    """Delete my own lone random room (used when merging into an older one). False if someone joined meanwhile."""
    index_path = f"openRooms/random/{room.code}"
    backend.delete(index_path)
    seats = as_children(backend.get(f"rooms/{room.code}/seats"))
    if set(seats) - {str(room.seat)}:  # a player slipped in: keep the room and list it again
        backend.put(index_path, {"createdAt": SERVER_TIME, "updatedAt": SERVER_TIME, "hostUid": backend.uid})
        return False
    backend.delete(f"rooms/{room.code}/meta")
    free_seat(backend, room.code, room.seat)
    return True


def leave_room_on(backend, room):
    """Before start: free my seat (delete the room if I was alone). After start: write left/{seat}, and the
    last player out (per start.seats; ghosts count as gone) deletes the room. Until then the others see
    left/{seat} and show who left."""
    base = f"rooms/{room.code}"
    start = backend.get(f"{base}/start")
    started = isinstance(start, dict)
    presence = as_children(backend.get(f"{base}/presence"))
    now_ms = backend.now_ms()
    if not started:
        seats = as_children(backend.get(f"{base}/seats"))
        ghosts = {k for k in seats if k != str(room.seat) and seat_gone(presence.get(k), now_ms)}
        alone = not (set(seats) - {str(room.seat)} - ghosts)  # ghosts (killed apps) don't count as company
        if room.random and alone:  # only unlist the room if nobody else is still waiting in it
            unlist(backend, room.code)
        if alone:
            # whole-node deletes: the rules let a seated player clear seats/presence, but not one ghost's child
            for part in ("meta", "presence", "seats"):
                backend.delete(f"{base}/{part}")
            return
        free_seat(backend, room.code, room.seat)
        return
    backend.put(f"{base}/left/{room.seat}", True)
    left = as_children(backend.get(f"{base}/left"))
    start_seats = [int(s) for s in start.get("seats", []) if str(s).isdigit()]
    if all(str(s) in left or seat_gone(presence.get(str(s)), now_ms) for s in start_seats):
        for part in ("moves", "chat", "presence", "left", "start", "meta", "seats"):
            backend.delete(f"{base}/{part}")


class MatchStep:
    def __init__(self):
        self.room = None
        self.abandoned = False
        self.events = []


class Matchmaker:
    """Random matchmaking, run by the phones with conditional writes (no server code).
    step(now, room) is called every frame-ish by the session:
      room is None  -> try the oldest fresh random room with a free seat, no start and >= JOIN_MIN_LEFT left,
                       else create one
      lone creator  -> every SEARCH_POLL, if an older fresh random room exists (free seat, no start,
                       >= JOIN_MIN_LEFT left), abandon mine and join it
    Finished once the room has another player (the creator isn't alone anymore)."""

    def __init__(self, backend, name, rng=None, timeout=RANDOM_TIMEOUT):
        self.backend, self.name = backend, name
        self.rng = rng or random.SystemRandom()
        self.timeout = timeout
        self.finished = False
        self.next_check = 0.0
        self.draft = {}  # half-made room kept across retries

    def index_entries(self):
        return read_index(self.backend)

    def _room_started(self, code):
        try:
            return self.backend.get(f"rooms/{code}/start") is not None
        except BackendError:
            return True  # assume started if unsure -> skip it

    def _time_left(self, entry):
        created = entry.get("createdAt")
        if not isinstance(created, (int, float)):
            return 0.0
        elapsed = max(0, (self.backend.now_ms() - created) / 1000)
        return max(0.0, self.timeout - elapsed)

    def _joinable(self, code, entry, my_uid):
        if self._room_started(code) or self._time_left(entry) < JOIN_MIN_LEFT:
            return False
        try:
            seats = as_children(self.backend.get(f"rooms/{code}/seats"))
        except BackendError:
            return False
        if len(seats) >= CAPACITY:
            return False
        # my own room is only a ghost from an earlier session if nobody else is in it
        return entry.get("hostUid") != my_uid or any(
            isinstance(v, dict) and v.get("uid") != my_uid for v in seats.values())

    def _find_or_create(self):
        if self.draft:  # a create that failed half way: finish it before looking at anyone else's room
            room = create_room_on(self.backend, self.name, True, self.rng, self.draft)
            self.draft = {}
            return room
        uid = self.backend.uid
        for _created, code, entry in self.index_entries():
            if not self._joinable(code, entry, uid):
                continue
            try:
                return join_existing(self.backend, code, self.name)
            except RoomError:
                continue
        room = create_room_on(self.backend, self.name, True, self.rng, self.draft)
        self.draft = {}
        return room

    def _should_merge(self, room):
        if not (room.random and room.seat == 1 and len(room.seats) == 1):
            return False
        entries = self.index_entries()
        mine = next(((c, k) for c, k, _e in entries if k == room.code), None)
        if mine is None:
            return False
        uid = self.backend.uid
        for c, k, e in entries:
            if k == room.code or e.get("hostUid") == uid:
                continue
            if (c, k) >= mine:
                continue
            if self._joinable(k, e, uid):
                return True
        return False

    def step(self, now, room):
        out = MatchStep()
        if room is None:
            room = out.room = self._find_or_create()
            self.next_check = now + SEARCH_POLL
        # lone creator: keep the matchmaker alive so it can merge into an older room
        if room.seat == 1 and len(room.seats) == 1:
            if now >= self.next_check:
                self.next_check = now + SEARCH_POLL
                if self._should_merge(room) and abandon_lone_room(self.backend, room):
                    out.abandoned = True
                    out.events.append({"type": "searching"})
                    self.finished = False
                    return out
            self.finished = False
            return out
        self.finished = True
        return out


# =====================================================================
# SESSION
# =====================================================================

class Session:
    """The single online session. Public methods are called from the game thread and only enqueue work;
    step() (run by a background thread, or by tests) does all the networking."""

    def __init__(self, backend=None, clock=time.monotonic, rng=None, threaded=True):
        self._backend = backend
        self._clock = clock
        self._rng = rng or random.SystemRandom()
        self._threaded = threaded
        self._commands = collections.deque()
        self._events = collections.deque()     # (epoch, event)
        self._outbox = collections.deque()     # (seq, f, c, t) waiting to be sent
        self._epoch = 0                        # bumped by every command that replaces the session state
        self._search_epoch = 0
        self._search_retry = 0.0
        self._name = "Player"
        self.room = None
        self.search = None
        self._start = None                     # {players: k, seats: [...]} or None
        self._found = False                    # am I in start.seats?
        self._random_deadline = None           # clock() time at which the random countdown hits 0
        self._chat_out = None                  # latest quick-chat index waiting to be written
        self._online_count = None              # last "players online" figure (None = not known yet)
        self._online_next = 0.0                # clock() time of the next online/ write
        self._listed = False                   # do I have an entry in online/?
        self._online_retry = 0.0               # clock() time before which a failed delete is not retried
        self._menu_seen = -1e9                 # clock() time the online menu screens were last shown
        self._clean_next = None                # clock() time of the next clean_up sweep (None = not yet scheduled)
        self._rematching = False               # a rematch is being set up: the old game must not look "started"
        self._stream = None                    # StreamConnection of the current room
        self._stream_room = None               # the room the stream (or its backoff) belongs to
        self._stream_gen = 0                   # bumped per connection; items of an older one are dropped
        self._stream_next = 0.0                # clock() time before which no (re)connect is tried
        self._stream_sink = collections.deque()  # (gen, kind, payload) from the stream thread
        self._wake = threading.Event()
        self._thread = None

    # ---- state seen by the game ----
    # The worker thread replaces room/_start at any time, so each property reads them once into locals.

    @property
    def code(self):
        room = self.room
        return room.code if room and not self._rematching else None

    @property
    def seat(self):
        room, start = self.room, self._start
        if not room:
            return None
        if start:
            seats = start["seats"]
            return seats.index(room.seat) + 1 if room.seat in seats else None   # contiguous 1..k
        return room.seat

    @property
    def is_random(self):
        room = self.room
        return bool(room and room.random)

    @property
    def players(self):
        room, start = self.room, self._start
        if start:
            return start["players"]            # the actual game size (k)
        return room.capacity if room else 0    # 4 (the lobby shows 4 seat rows)

    @property
    def seed(self):
        room = self.room
        return room.seed if room else None

    @property
    def seats(self):
        room, start = self.room, self._start
        if not room:
            return {}
        names = room.seats
        if start:
            # contiguous mapping: {1: name1, ..., k: namek}
            return {i + 1: names[real] for i, real in enumerate(start["seats"]) if real in names}
        return dict(names)

    @property
    def lobby(self):
        """[(real_seat, name, is_me)] in join order (lobby rows, top to bottom)."""
        room = self.room
        if not room or self._rematching:
            return []
        return [(s, room.seats[s], s == room.seat) for s in room.order if s in room.seats]

    @property
    def connected(self):
        room = self.room
        return room.connected if room else True

    @property
    def started(self):
        return self._start is not None and not self._rematching

    @property
    def found(self):
        return self._found and not self._rematching

    @property
    def is_host(self):
        room = self.room
        seats = room.seats if room else None
        return bool(seats) and room.order[0] == room.seat  # first to have joined of those still seated

    @property
    def can_start(self):
        """Private rooms only: the host can press Start once 2+ players are seated and not started."""
        room = self.room
        if room and not self._start and not room.random:
            return self.is_host and len(room.seats) >= 2
        return False

    @property
    def seconds_left(self):
        room, start, deadline = self.room, self._start, self._random_deadline
        if room and room.random and start is None and deadline is not None:
            return max(0, int(deadline - self._clock()))
        return 0

    @property
    def players_online(self):
        return self._online_count

    # ---- commands (game thread) ----

    def _command(self, kind, *args, new_epoch=False):
        if new_epoch:
            self._epoch += 1
        self._commands.append((kind, self._epoch, args))
        self._wake.set()
        if self._threaded and self._thread is None:
            self._thread = threading.Thread(target=self._run, name="azugo-online", daemon=True)
            self._thread.start()

    def create_room(self, name):
        self._name = name
        self._command("create", name, new_epoch=True)

    def join_room(self, code, name):
        self._name = name
        self._command("join", normalise_code(code), name, new_epoch=True)

    def quick_match(self, name):
        self._name = name
        self._command("match", name, new_epoch=True)

    def leave(self):
        self._command("leave", new_epoch=True)

    def send_chat(self, index):
        """Quick chat (game started only). Only the newest unsent message is kept; a lost one is not retried."""
        self._chat_out = int(index)
        self._wake.set()

    def rematch(self, name):
        """Leave the finished private game and meet its players in a new room (same code on every phone)."""
        self._name = name
        self._rematching = True  # the old game's state is hidden until the new room is entered (see started)
        self._command("rematch", name, new_epoch=True)

    def touch_menu(self):
        """Call every frame while an online menu screen is showing: that counts as being online."""
        self._menu_seen = self._clock()

    def touch_app(self):
        """Call every frame from the main loop: the app being open counts as being online. The first call also
        starts the worker (creating the online/ entry and fetching the player count) instead of waiting for an
        online menu. While the app is paused the frames stop, so the entry is removed about a second later."""
        self._menu_seen = self._clock()
        if self._threaded and self._thread is None:
            self._command("count")

    def refresh_players_online(self):
        """Ask the worker to re-read the online-player count (see players_online)."""
        self._command("count")

    def check_presence(self):
        """Read the presence stamps now (REST) and emit a presence event for every other seat that is fresh.
        The game calls it when someone has been silent for a while, so a missed or deduped event cannot make a live player look gone."""
        self._command("presence")

    def reconnect_stream(self):
        """Restart the room stream (app back in the foreground: the old connection may be dead without knowing)."""
        self._command("reconnect")

    def start_game(self):
        """Host only (private rooms): write the start record."""
        self._command("start")

    def resume(self):
        """Re-emit the whole move log from move 1 (used by Resync)."""
        self._command("resume")

    def send_move(self, seq, f, c, t, seat=None):
        """Queue a move. seat (the game's contiguous seat) writes the move on behalf of that player (turn
        timeout played by another phone); None = my own seat."""
        real = None
        if seat is not None:
            seats = self._start["seats"] if self._start else []
            if not 1 <= int(seat) <= len(seats):
                return
            real = int(seats[int(seat) - 1])
        self._outbox.append((int(seq), int(f), str(c), int(t), real))
        self._wake.set()

    def poll_events(self):
        out = []
        while True:
            try:
                epoch, event = self._events.popleft()
            except IndexError:
                break
            if epoch == self._epoch:  # drop events from a session that has been left or replaced
                out.append(event)
        return out

    def shutdown(self):
        """App exit: stop the worker, then best-effort leave so the room is not orphaned."""
        self._threaded = False
        self._wake.set()
        if self._thread is not None:
            self._thread.join(2)
        self._stop_stream()
        try:
            self._do_leave()
            if self._listed and self._backend is not None:
                self._backend.delete(f"online/{self._backend.uid}")
        except Exception:  # noqa: BLE001 - exiting anyway
            log.exception("leave on shutdown failed")

    # ---- worker ----

    def _run(self):
        while self._threaded:
            began = self._clock()
            try:
                self.step()
            except Exception:  # keep the worker alive whatever happens
                log.exception("online worker error")
            if self._clock() - began > 5:
                log.warning("online worker step took %.0fs", self._clock() - began)
            self._wake.wait(0.1)
            self._wake.clear()

    def _emit(self, epoch, event):
        self._events.append((epoch, event))

    def _need_backend(self, epoch):
        if self._backend is None:
            try:
                self._backend = make_firebase_backend()
            except ConfigError as e:
                self._emit(epoch, {"type": "error", "message": str(e)})
                return None
        return self._backend

    def step(self):
        """One pass of work: commands, matchmaking, then the room loop. Safe to call as often as you like."""
        now = self._clock()
        while self._commands:
            kind, epoch, args = self._commands.popleft()
            self._handle(kind, epoch, args, now)
        self._drain_stream(now)
        self._step_online(now)
        self._step_clean(now)
        if self.search is not None:
            self._step_search(now)
        if self.room is not None:
            self._step_room(now)
        self._sync_stream(now)

    def _handle(self, kind, epoch, args, now):
        try:
            if kind == "leave":
                self._do_leave()
            elif kind == "resume":
                room = self.room
                if room:
                    room.last_seq = 0
                    room.next_poll = 0.0
                    if self._stream_wanted(room):
                        self._resync_mirror(room)
            elif kind == "reconnect":
                self._stop_stream()  # _sync_stream starts a fresh one at once
                self._stream_next = 0.0
                if self.room:
                    self.room.stream_fails = self.room.stream_rejects = 0
                    self.room.use_poll = False
            elif kind == "presence":
                self._do_presence()
            elif kind == "start":
                self._do_start(epoch)
            elif kind == "count":
                self._do_count()
            elif kind == "rematch":
                self._do_rematch(epoch, now, args[0])
            else:
                backend = self._need_backend(epoch)
                if backend is None:
                    return
                self._do_leave()
                if kind == "create":
                    draft = {}
                    self._enter_room(self._retry(lambda: create_room_on(backend, args[0], False,
                                                                        self._rng, draft)), epoch, now)
                elif kind == "join":
                    self._enter_room(self._retry(lambda: join_existing(backend, args[0], args[1])), epoch, now)
                elif kind == "match":
                    self.search = Matchmaker(backend, args[0], self._rng)
                    self._search_epoch, self._search_retry = epoch, 0.0
                    self._emit(epoch, {"type": "searching"})
        except RoomError as e:
            self._emit(epoch, {"type": "error", "message": str(e)})
        except BackendError as e:
            log.warning("online command %s failed: %s", kind, e)
            self._emit(epoch, {"type": "error", "message": "Could not reach the server"})

    @staticmethod
    def _retry(action, attempts=4):
        """Run a create/join, retrying network failures (a lost reply to a seat claim is safe to repeat)."""
        for attempt in range(attempts):
            try:
                return action()
            except BackendError as e:
                if not e.transient or attempt == attempts - 1:
                    raise

    def _clear_room(self):
        self.room = None
        self._start = None
        self._found = False
        self._random_deadline = None
        self._outbox.clear()

    def _do_leave(self):
        room = self.room
        if room is not None:
            log.warning("leaving room %s as seat %s (game %s): this phone asked to leave, was replaced by another "
                        "room, or the app is exiting", room.code, room.seat, "started" if self._start else "not started")
        self.search = None
        self._clear_room()
        self._chat_out = None
        if room is not None and self._backend is not None:
            try:
                self._retry(lambda: leave_room_on(self._backend, room), attempts=6)
            except BackendError as e:
                log.warning("leave failed: %s", e)

    @staticmethod
    def _rematch_open(backend, room):
        """Is there anyone to play again with? Yes if the rematch room already exists, or another player of the
        finished game is still around (has neither left nor gone quiet)."""
        if backend.get(f"rooms/{rematch_code(room.code)}/meta") is not None:
            return True
        base = f"rooms/{room.code}"
        start = backend.get(f"{base}/start")
        left = as_children(backend.get(f"{base}/left"))
        presence = as_children(backend.get(f"{base}/presence"))
        now_ms = backend.now_ms()
        others = [str(x) for x in (start or {}).get("seats", []) if str(x) != str(room.seat)]
        return any(x not in left and not seat_gone(presence.get(x), now_ms) for x in others)

    def _do_rematch(self, epoch, now, name):
        try:
            self._rematch(epoch, now, name)
        finally:
            self._rematching = False

    def _rematch(self, epoch, now, name):
        backend = self._need_backend(epoch)
        if backend is None:
            return
        room = self.room
        open_ = room is not None and self._rematch_open(backend, room)
        seed = self._rng.randrange(1, 2 ** 32)
        new = None
        if open_:
            try:
                new = self._retry(lambda: rematch_on(backend, rematch_code(room.code), seed, name))
            except RoomError:  # e.g. the others already started their new game
                pass
        self._do_leave()  # only now: the rematch room exists before "left" is written
        if new is None:
            self._emit(epoch, {"type": "error", "message": "Could not join game"})
            return
        self._enter_room(new, epoch, now)

    def _do_presence(self):
        room = self.room
        if room is None:
            return
        now_ms = self._backend.now_ms()
        presence = as_children(self._backend.get(f"rooms/{room.code}/presence"))
        stale = []
        for real in room.seats:
            cseat = self._contiguous(real)
            stamp = presence.get(str(real))
            if real == room.seat or cseat is None:
                continue
            age = (now_ms - stamp) / 1000 if isinstance(stamp, (int, float)) else None
            log.warning("presence check: seat %s last heartbeat %s ago (stream %s)", real,
                        "never" if age is None else f"{age:.0f}s", "off" if room.use_poll else "on")
            if age is not None and age * 1000 <= PRESENT_FRESH_MS:
                room.presence_seen[real] = stamp
                self._emit(room.epoch, {"type": "presence", "seat": cseat})
            else:
                stale.append(cseat)
        # the game only gives up on a player once a check like this has confirmed their heartbeat is stale
        self._emit(room.epoch, {"type": "presence_check", "stale": stale})

    def _do_count(self):
        try:
            if self._backend is None:
                self._backend = make_firebase_backend()
            self._online_count = count_online(self._backend)
        except (ConfigError, BackendError) as e:  # keep the old figure; no error event for a cosmetic number
            log.warning("player count failed: %s", e)

    def _step_online(self, now):
        """Keep my entry in online/ fresh while I'm in an online menu, a room or searching; remove it once I'm not."""
        if self._backend is None:
            return
        active = self._is_active(now)
        try:
            if active:
                if now < self._online_next:
                    return
                self._online_next = now + ONLINE_BEAT
                self._backend.put(f"online/{self._backend.uid}", {"t": SERVER_TIME})
                self._listed = True
            elif self._listed and now >= self._online_retry:
                self._backend.delete(f"online/{self._backend.uid}")
                self._listed = False
        except BackendError as e:
            self._online_retry = now + 3.0
            log.warning("online presence failed: %s", e)

    def _is_active(self, now):
        """In an online menu, a room or a search: counts as online and takes part in the clean-up."""
        return self.room is not None or self.search is not None or now - self._menu_seen < 1.0

    def _step_clean(self, now):
        """Every online phone silently sweeps dead rooms and stale entries (see clean_up): no janitor needed.
        Not during a game: ~15 requests on the worker thread would delay moves and heartbeats."""
        if self._backend is None or not self._is_active(now) or self._start is not None:
            return
        if self._clean_next is None:  # first time active: don't sweep at once
            self._clean_next = now + CLEAN_EVERY
        if now < self._clean_next:
            return
        self._clean_next = now + CLEAN_EVERY * (1 + random.random())
        room = self.room
        try:
            clean_up(self._backend, room.code if room else None)
        except BackendError as e:
            log.warning("clean-up failed: %s", e)

    def _do_start(self, epoch):
        room = self.room
        if room is None or self._start is not None:
            return
        if room.order[0] != room.seat:  # not the host
            return
        start = self._retry(lambda: write_start(self._backend, room))
        if start is None:
            self._emit(epoch, {"type": "error", "message": "Not enough present players"})
            return
        self._adopt_start(room, start, epoch)

    def _enter_room(self, room, epoch, now):
        room.epoch = epoch
        room.next_poll = room.next_hb = room.last_activity = now
        if room.random:
            # countdown follows the room's createdAt, not my local join time
            if isinstance(room.created_at_ms, (int, float)):
                elapsed = max(0, (self._backend.now_ms() - room.created_at_ms) / 1000)
                remaining = max(0.0, RANDOM_TIMEOUT - elapsed)
                self._random_deadline = now + remaining
            else:
                self._random_deadline = now + RANDOM_TIMEOUT
        self.room = room
        self._emit(epoch, {"type": "seats"})
        self._emit(epoch, {"type": "joined", "code": room.code})

    def _step_search(self, now):
        if now < self._search_retry:
            return
        try:
            result = self.search.step(now, self.room)
        except BackendError as e:
            log.warning("matchmaking step failed: %s", e)
            self._search_retry = now + 3
            return
        for event in result.events:
            self._emit(self._search_epoch, event)
        if result.abandoned:
            self.room = None
            self._outbox.clear()
        if result.room is not None:
            self._enter_room(result.room, self._search_epoch, now)
        if self.search.finished:
            self.search = None

    def _step_room(self, now):
        room = self.room
        if room.use_poll and now >= room.stream_retry:  # streaming is always the default: try it again
            room.use_poll = False
            room.stream_fails = room.stream_rejects = 0
        streaming = self._stream_wanted(room)
        # no live stream yet (connecting, backing off, or just dropped): poll as a bridge so nothing is missed
        bridging = streaming and (not room.mirror_ready or self._stream is None)
        try:
            self._flush_moves(room, now)
            self._flush_chat(room, now)
            if now >= room.next_hb:
                self._heartbeat(room, now)
                room.rest_fails = 0
            if (not streaming or bridging) and now >= room.next_poll:  # with a live stream reads arrive via _drain_stream
                self._poll(room, now)
                room.poll_fails = 0
                if self._start is not None:
                    interval = min(POLL_SLOW, POLL_FAST + (now - room.last_activity) / 10)
                else:
                    interval = POLL_LOBBY
                room.next_poll = now + interval
            if room.random and self._start is None:
                self._maybe_auto_start(room, now)
        except BackendError as e:
            if streaming and not bridging:
                room.rest_fails += 1
            else:
                room.poll_fails += 1
                room.next_poll = now + min(8, 2 ** room.poll_fails)
            log.warning("room request failed: %s", e)
        if streaming:
            if self._stream is not None and not room.mirror_ready and now - room.last_rx > FIRST_SNAPSHOT_WAIT:
                self._stream_ended(room, "dead", None, now)
            if bridging:
                room.connected = room.poll_fails == 0 and room.send_fails == 0
            else:
                room.connected = (now - room.last_rx < STREAM_STALE
                                  and room.rest_fails == 0 and room.send_fails == 0)
        else:
            room.connected = room.poll_fails == 0 and room.send_fails == 0

    # ---- streaming ----

    def _stream_wanted(self, room):
        """Stream mode for this room? (False: polling - disabled, fell back, or a backend without streaming.)"""
        return bool(STREAMING and room is not None and not room.use_poll and hasattr(self._backend, "stream_url"))

    def _stop_stream(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def _sync_stream(self, now):
        """Level-triggered, end of every step: the stream follows self.room whoever set, cleared or replaced it."""
        room = self.room
        if room is None or not self._stream_wanted(room):
            self._stop_stream()
            self._stream_room = None if room is None else self._stream_room
            return
        if room is not self._stream_room:
            self._stop_stream()
            self._stream_room, self._stream_next = room, 0.0
        if self._stream is None and now >= self._stream_next:
            try:
                url = self._backend.stream_url(f"rooms/{room.code}")
            except BackendError as e:
                log.warning("stream auth failed: %s", e)
                room.stream_fails += 1
                self._stream_next = now + STREAM_BACKOFF[min(room.stream_fails, len(STREAM_BACKOFF)) - 1]
                return
            self._stream_gen += 1
            room.mirror_ready, room.last_rx = False, now
            self._stream = StreamConnection(url, self._stream_gen, self._stream_sink, self._wake, self._backend.ctx)

    def _drain_stream(self, now):
        """Apply everything the stream thread queued, then run _process once on the mirror."""
        sink, room = self._stream_sink, self.room
        while sink:
            gen, kind, payload = sink.popleft()
            if gen != self._stream_gen or room is None or self._stream is None or self._stream_room is not room:
                continue  # an old connection, no room, or the stream still belongs to the room just left
            if kind in ("put", "patch"):
                room.last_rx = now
                root = kind == "put" and payload.get("path") == "/"
                if root or room.mirror_ready:  # patches before the first snapshot would apply to nothing
                    room.mirror = apply_event(room.mirror, kind, payload)
                    room.mirror_dirty = True
                    if root:
                        room.mirror_ready = True
                        room.stream_since = now  # fails/rejects reset only once the stream proves stable
            elif kind == "keep-alive":
                room.last_rx = now
            else:
                self._stream_ended(room, kind, payload, now)
        if room is not None and room is self.room and room.mirror_dirty and room.mirror_ready:
            room.mirror_dirty = False
            try:
                self._process(room, self._mirror_view(room), now)
            except BackendError as e:
                log.warning("processing the room failed: %s", e)

    def _stream_ended(self, room, kind, payload, now):
        """The stream stopped (dead/eof/error), was cancelled by the server, or its token expired."""
        self._stop_stream()
        if kind == "auth_revoked":  # token expired: reconnect at once with a refreshed one
            self._backend.id_token = None
            self._stream_next = now
            return
        lived = now - room.stream_since if room.mirror_ready else 0.0
        if lived >= STREAM_STABLE:  # it was healthy: forget earlier trouble
            room.stream_fails = room.stream_rejects = 0
        room.stream_fails += 1
        if payload == 401:  # expired token, not the connection limit: refresh and retry, never counts as a refusal
            self._backend.id_token = None
        else:
            # refused by the server, or never delivered a snapshot, or died soon after one (flapping)
            refused = kind == "cancel" or isinstance(payload, int) or lived < STREAM_STABLE
            if refused:
                room.stream_rejects += 1
                if kind == "cancel" or room.stream_rejects >= STREAM_FAILS_BEFORE_FALLBACK:
                    room.use_poll, room.next_poll, room.stream_retry = True, now, now + STREAM_RETRY
                    log.warning("room stream refused (%s %s) %d times: polling this room for %ds",
                                kind, payload, room.stream_rejects, STREAM_RETRY)
                    return
        delay = STREAM_BACKOFF[min(room.stream_fails, len(STREAM_BACKOFF)) - 1]
        log.warning("room %s stream ended (%s%s) after %.0fs with a snapshot; failure %d in a row, refusals %d/%d; "
                    "reconnecting in %ds, polling meanwhile", room.code, kind, f" {payload}" if payload else "",
                    lived, room.stream_fails, room.stream_rejects, STREAM_FAILS_BEFORE_FALLBACK, delay)
        self._stream_next = now + delay

    @staticmethod
    def _mirror_view(room):
        """The same view dict _read_poll builds, from the mirror: every part present, moves after last_seq only."""
        m = room.mirror
        after = move_key(room.last_seq + 1)
        return {"start": start_from_mirror(m.get("start")), "seats": m.get("seats"), "presence": m.get("presence"),
                "chat": m.get("chat"), "left": m.get("left"),
                "moves": {k: v for k, v in (m.get("moves") or {}).items() if k >= after},
                "fetched": {"start", "seats", "presence", "moves", "chat", "left"}, "via": "stream mirror"}

    def _resync_mirror(self, room):
        """resume() in stream mode: replace the mirror with a fresh REST read; the log is emitted again from move 1."""
        try:
            room.mirror = normalise(self._backend.get(f"rooms/{room.code}")) or {}
            room.mirror_ready = True
        except BackendError as e:
            log.warning("resync read failed: %s", e)  # the mirror we have is replayed instead
        room.mirror_dirty = True

    def _maybe_auto_start(self, room, now):
        """Random rooms: write start at the 4th seat or the deadline. Abandon + emit noplayers if < 2 present
        at the deadline."""
        full = len(room.seats) >= room.capacity
        deadline_up = self._random_deadline is not None and now >= self._random_deadline
        if not full and not deadline_up:
            return
        present = present_seats_for(self._backend, room)
        if len(present) < 2:
            if deadline_up:
                self._abandon_random(room)
            return
        start = write_start(self._backend, room)
        if start is not None:
            self._adopt_start(room, start, room.epoch)

    def _abandon_random(self, room):
        try:
            seats = as_children(self._backend.get(f"rooms/{room.code}/seats"))
            if not (set(seats) - {str(room.seat)}):
                self._backend.delete(f"openRooms/random/{room.code}")
                self._backend.delete(f"rooms/{room.code}/meta")
            free_seat(self._backend, room.code, room.seat)
        except BackendError as e:
            log.warning("abandon random failed: %s", e)
        log.warning("random room %s: countdown ended with fewer than 2 players present, giving up on it", room.code)
        self._emit(room.epoch, {"type": "noplayers"})
        self.search = None  # else the lone-creator matchmaker keeps going and creates a fresh room
        self._clear_room()

    def _adopt_start(self, room, start, epoch):
        if self._start is not None:
            return  # already adopted
        if room.seat in start["seats"]:
            self._start = start
            self._found = True
            if room.indexed:  # the room is no longer joinable: drop the index entry
                unlist(self._backend, room.code)
                room.indexed = False
            self._emit(epoch, {"type": "started", "players": start["players"], "seats": start["seats"]})
        else:
            # raced out: release my seat and either restart search (random) or error (private)
            log.warning("room %s: the start record (seats %s, %s players) does not include my seat %s: I was too late",
                        room.code, start.get("seats"), start.get("players"), room.seat)
            try:
                free_seat(self._backend, room.code, room.seat)
            except BackendError:
                pass
            if room.random:
                self.search = Matchmaker(self._backend, self._name, self._rng)
                self._search_epoch = epoch
                self._emit(epoch, {"type": "searching"})
            else:
                self._emit(epoch, {"type": "error", "message": "Game already started"})
            self.room = None
            self._random_deadline = None

    def _flush_moves(self, room, now):
        backend = self._backend
        while self._outbox and now >= room.send_retry:
            seq, f, c, t, on_behalf = self._outbox[0]
            body = {"seat": room.seat if on_behalf is None else on_behalf, "f": f, "c": c, "t": t}  # real seat
            path = f"rooms/{room.code}/moves/{move_key(seq)}"
            try:
                if not backend.put_if_absent(path, body):
                    existing = backend.get(path)  # a retry after a lost response finds our own move
                    # a lost race is only a problem for a move I already played locally; a timeout move
                    # written for someone else is simply dropped when the real move got there first
                    if existing != body and on_behalf is None:
                        self._emit(room.epoch, {"type": "error", "message": "Move rejected"})
            except BackendError as e:
                if on_behalf is not None and e.status in (401, 403):
                    log.warning("database rules refused a timeout move written for seat %s", on_behalf)
                    self._outbox.popleft()  # the rules don't let me write for another seat: give up on it
                    continue
                room.send_fails += 1
                room.send_retry = now + min(8, 2 ** room.send_fails)
                return
            room.send_fails = 0
            self._outbox.popleft()
            room.last_activity = now

    def _flush_chat(self, room, now):
        index, self._chat_out = self._chat_out, None
        if index is None or self._start is None:
            return
        try:
            self._backend.put(f"rooms/{room.code}/chat/{room.seat}", {"i": index, "t": SERVER_TIME})
            room.last_activity = now
        except BackendError as e:  # cosmetic: dropped
            log.warning("chat not sent: %s", e)

    def _process_chat(self, room, chat):
        """Emit a chat event for every other seat whose slot changed since the last look. The first look only
        records what is already there, so joining (or resyncing) never replays old messages."""
        first = room.chat_seen is None
        seen = {} if first else room.chat_seen
        now_ms = self._backend.now_ms() if self._stream_wanted(room) else None
        for key, value in as_children(chat).items():
            if not (str(key).isdigit() and isinstance(value, dict)):
                continue
            seat, stamp = int(key), value.get("t")
            if seen.get(seat) == stamp:
                continue
            seen[seat] = stamp
            cseat, index = self._contiguous(seat), value.get("i")
            if first or seat == room.seat or cseat is None or not isinstance(index, (int, float)):
                continue
            if now_ms is not None and isinstance(stamp, (int, float)) and now_ms - stamp > STREAM_CHAT_MAX_AGE_MS:
                continue  # stream mode: sent while I was offline, too late to show
            self._emit(room.epoch, {"type": "chat", "seat": cseat, "i": int(index)})
        room.chat_seen = seen

    def _heartbeat(self, room, now):
        backend = self._backend
        room.next_hb = now + HEARTBEAT
        backend.put(f"rooms/{room.code}/presence/{room.seat}", SERVER_TIME)
        room.last_hb = now
        if room.indexed:
            backend.patch(f"openRooms/random/{room.code}", {"updatedAt": SERVER_TIME})

    def _contiguous(self, real_seat):
        """Translate a real seat number to the game's contiguous 1..k. Before start, returns the real seat."""
        if self._start:
            seats = self._start["seats"]
            if real_seat in seats:
                return seats.index(real_seat) + 1
            return None
        return real_seat

    def _poll(self, room, now):
        self._process(room, self._read_poll(room), now)

    def _read_poll(self, room):
        """REST view of the room: {part: value} for the parts read this time, plus "fetched" (their names; a part
        that was not read is different from one that is empty). Before start: start, seats, presence. After
        start: moves after last_seq, chat, left, and seats + presence on the first and every STATUS_EVERY-th poll."""
        base = f"rooms/{room.code}"
        started = self._start is not None
        if started:
            room.polls += 1
        wanted = [] if started else ["start"]
        if not started or room.polls == 1 or room.polls % STATUS_EVERY == 0:
            wanted += ["seats", "presence"]
        if started:
            wanted += ["moves", "chat", "left"]
        view = {}
        for part in wanted:
            extra = {"start_at": move_key(room.last_seq + 1)} if part == "moves" else {}
            view[part] = self._backend.get(f"{base}/{part}", **extra)
        view["fetched"] = set(wanted)
        view["via"] = "poll"
        return view

    def _process(self, room, view, now):
        """Turn a view of the room (see _read_poll) into events. Parts missing from view["fetched"] are skipped.
        view["moves"] must only hold moves after room.last_seq."""
        got = view["fetched"]
        names = order = None
        if "seats" in got:
            raw = as_children(view["seats"])
            room.first_seen = {k: room.first_seen.get(k, self._backend.now_ms()) for k, v in raw.items()
                               if isinstance(v, dict) and not isinstance(v.get("t"), (int, float))}
            names, order = seats_to_names(raw), seats_to_order(raw, room.first_seen)
            if room.seat not in names:  # my seat vanished: the room was deleted under us (or a bad read/mirror)
                if self._seat_gone(room, view.get("via", "?")):
                    self._room_closed(room)
                elif self._stream_wanted(room):
                    self._resync_mirror(room)
                return
        if "start" in got and self._start is None:  # before seats/presence, so seat translation works for them
            start = view["start"]
            if isinstance(start, dict):
                self._adopt_start(room, start, room.epoch)
                if self.room is None:  # raced out
                    return
        if names is not None:
            if names != room.seats or order != room.order:
                room.seats, room.order = names, order
                room.last_activity = now
                self._emit(room.epoch, {"type": "seats"})
            if room.indexed and room.full:
                unlist(self._backend, room.code)
                room.indexed = False
        if "presence" in got:
            for key, stamp in as_children(view["presence"]).items():
                seat = int(key) if str(key).isdigit() else None
                if seat and seat != room.seat and room.presence_seen.get(seat) != stamp:
                    room.presence_seen[seat] = stamp
                    cseat = self._contiguous(seat)
                    if cseat is not None:
                        self._emit(room.epoch, {"type": "presence", "seat": cseat})
        if self._start is None:  # moves, chat and left only exist after start
            return
        if "moves" in got:
            moves = as_children(view["moves"])
            for key in sorted(moves):
                try:
                    seq = int(key[1:])
                    m = moves[key]
                    event_seat = self._contiguous(int(m["seat"]))
                    if event_seat is None:
                        break  # move from a seat not in start.seats? ignore
                    event = {"type": "move", "seq": seq, "seat": event_seat, "f": int(m["f"]),
                             "c": str(m["c"]), "t": int(m["t"])}
                except (KeyError, TypeError, ValueError):
                    break
                if seq != room.last_seq + 1:
                    break
                room.last_seq = seq
                room.last_activity = now
                self._emit(room.epoch, event)
        if "chat" in got:
            self._process_chat(room, view["chat"])
        if "left" in got:
            for key in as_children(view["left"]):
                seat = int(key) if str(key).isdigit() else None
                if seat and seat != room.seat and seat not in room.left_seen:
                    room.left_seen.add(seat)
                    cseat = self._contiguous(seat)
                    self._emit(room.epoch, {"type": "left", "seat": cseat if cseat is not None else seat})

    def _seat_gone(self, room, via="?"):
        """Fresh REST check before declaring the room closed (False = still there, or could not be checked).
        Logs what the server holds, so a "room closed" can be traced to who deleted what."""
        code = room.code
        try:
            if isinstance(self._backend.get(f"rooms/{code}/seats/{room.seat}"), dict):
                log.warning("room %s: the seats seen via %s lacked my seat %s, but the server still has it: "
                            "not closing, resyncing", code, via, room.seat)
                return False
            now_ms = self._backend.now_ms()
            meta = self._backend.get(f"rooms/{code}/meta")
            seats = sorted(as_children(self._backend.get(f"rooms/{code}/seats")))
            presence = as_children(self._backend.get(f"rooms/{code}/presence"))
            left = sorted(as_children(self._backend.get(f"rooms/{code}/left")))
            started = isinstance(self._backend.get(f"rooms/{code}/start"), dict)
        except BackendError as e:
            log.warning("room %s: seats seen via %s lacked my seat %s, but the server could not be asked (%s): "
                        "not closing", code, via, room.seat, e)
            return False
        ages = {k: f"{(now_ms - v) / 1000:.0f}s" for k, v in presence.items() if isinstance(v, (int, float))}
        if not isinstance(meta, dict) and not seats:
            verdict = ("the whole room was deleted: by the last player leaving, or by a clean-up that is allowed to once "
                       "the room is >120s old with every heartbeat >120s old (or no meta)")
        elif left:
            verdict = f"seat(s) {left} wrote left/ (they left, so I was told the room is gone)"
        else:
            verdict = "my seat was removed but the room still exists (someone deleted seats/ or my seat)"
        mine = "never" if room.last_hb is None else f"{self._clock() - room.last_hb:.0f}s ago"
        log.warning("room %s CLOSED (seen via %s): my seat %s is gone. %s. Server now: meta=%s, seats=%s, started=%s, "
                    "left=%s, heartbeat ages=%s. My last heartbeat succeeded %s; stream %s.", code, via, room.seat,
                    verdict, "present" if isinstance(meta, dict) else "MISSING", seats, started, left or "none", ages,
                    mine, "off (polling)" if room.use_poll else "on")
        return True

    def _room_closed(self, room):
        if self.search is not None:  # random game: just look for another room
            self._emit(room.epoch, {"type": "searching"})
        else:
            self._emit(room.epoch, {"type": "error", "message": "The room was closed"})
        self._clear_room()


session = Session()