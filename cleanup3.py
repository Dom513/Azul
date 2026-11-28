"""cleanup3.py - self-check for clean_up: dead rooms, stale index and stale online entries go; live ones stay."""
import copy

import online3 as o

NOW = 1_000_000


class Fake:
    uid = "me"

    def __init__(self, data):
        self.data = data

    def now_ms(self):
        return NOW

    def _parent(self, path):
        *head, last = path.split("/")
        node = self.data
        for part in head:
            node = node.get(part) if isinstance(node, dict) else None
        return node, last

    def get(self, path, start_at=None, order_by="$key", end_at=None, shallow=False):
        node, last = self._parent(path)
        node = node.get(last) if isinstance(node, dict) else None
        if shallow and isinstance(node, dict):
            return {k: True for k in node}
        if end_at is not None and isinstance(node, dict):
            return {k: v for k, v in node.items() if v["t"] <= end_at}
        return copy.deepcopy(node)

    def delete(self, path):
        node, last = self._parent(path)
        if isinstance(node, dict):
            node.pop(last, None)

    def patch(self, path, value):
        node, last = self._parent(path)
        for k, v in value.items():
            if v is None:
                node[last].pop(k, None)


def test_clean_up():
    old = {"createdAt": 0, "updatedAt": 0, "hostUid": "x"}
    db = Fake({
        "rooms": {"DEAD1": {"meta": {"createdAt": 0}, "presence": {"1": 0}},
                  "LIVE1": {"meta": {"createdAt": 0}, "presence": {"1": NOW - 1000}},
                  "NEW01": {"meta": {"createdAt": NOW - 1000}},
                  "NOMET": {"seats": {"1": {"uid": "x", "name": "a"}}}},
        "openRooms": {"random": {"DEAD1": old, "GONE1": old}},
        "online": {"a": {"t": 0}, "b": {"t": NOW}},
    })
    o.clean_up(db, limit=10)
    assert set(db.data["rooms"]) == {"LIVE1", "NEW01"}
    assert db.data["openRooms"]["random"] == {}
    assert set(db.data["online"]) == {"b"}


def test_join_order_and_host():
    rec = lambda uid, t: {"uid": uid, "name": uid, "t": t}
    # a(1) and b(2) joined; a left; c took the lowest free seat (1); a came back to seat 3
    seats = {"1": rec("c", 30), "2": rec("b", 20), "3": rec("a", 40)}
    assert o.seats_to_order(seats) == [2, 1, 3]  # b, c, a: b slid up to the top row
    old = {"uid": "old", "name": "o"}
    assert o.seats_to_order({"1": old, "2": rec("b", 5)}) == [1, 2]  # no t, there before me: earliest
    assert o.seats_to_order({"1": old, "2": rec("b", 5)}, {"1": 9}) == [2, 1]  # old-app joiner seen later: after b
    room = o.RoomState("R", 2, {"seed": 1}, o.seats_to_names(seats), o.seats_to_order(seats))
    s = o.Session(threaded=False)
    s.room = room
    assert s.is_host and [r[1] for r in s.lobby] == ["b", "c", "a"]


def test_rematch_hides_old_game():
    s = o.Session(threaded=False)
    s.room = o.RoomState("OLD12", 1, {"seed": 1}, {1: "a", 2: "b"})
    s._start, s._found = {"players": 2, "seats": [1, 2]}, True
    assert s.started and s.found and s.code == "OLD12"
    s._rematching = True  # what rematch() sets before the worker has built the new room
    assert not s.started and not s.found and s.code is None and s.lobby == []


class Rooms(Fake):
    uid = "me"

    def put_if_absent(self, path, value):
        node, last = self._parent(path)
        if last in node:
            return False
        node[last] = value
        return True


def test_rejoin_and_joinable():
    meta = {"players": 4, "seed": 1, "protocol": o.PROTOCOL, "random": False}
    db = Rooms({"rooms": {"R": {"meta": meta, "seats": {"2": {"uid": "bob", "name": "b"}}}}})
    room = o.join_existing(db, "R", "me")
    assert room.seat == 1  # lowest free seat
    taken = lambda *n: {str(i): {"uid": f"u{i}", "name": "x"} for i in n}
    for seats, expect in (((), 1), ((1,), 2), ((1, 2), 3), ((1, 3), 2), ((2, 3), 1), ((1, 2, 3), 4)):
        db.data["rooms"]["R"]["seats"] = taken(*seats)
        assert o.join_existing(db, "R", "me").seat == expect, seats

    mm = o.Matchmaker(db, "me")
    entry = {"createdAt": NOW - 1000, "updatedAt": NOW, "hostUid": "me"}
    seats = {"1": {"uid": "me", "name": "me"}}
    db.data["rooms"]["G"] = {"seats": seats}
    assert not mm._joinable("G", entry, "me")  # my own lone ghost room
    seats["2"] = {"uid": "bob", "name": "b"}
    assert mm._joinable("G", entry, "me")      # someone else is in it: rejoin allowed
    seats.update({"3": {"uid": "c", "name": "c"}, "4": {"uid": "d", "name": "d"}})
    assert not mm._joinable("G", entry, "me")  # full


def test_room_closed_needs_confirming():
    db = Fake({"rooms": {"R": {"seats": {"1": {"uid": "me", "name": "a"}}}}})
    s = o.Session(backend=db, threaded=False)
    s.room = room = o.RoomState("R", 1, {"seed": 1}, {1: "a"})
    s._process(room, {"fetched": {"seats"}, "seats": None}, 0)  # bad view, seat is really there
    assert s.room is room and not s.poll_events()
    db.data["rooms"]["R"]["seats"] = {}
    s._process(room, {"fetched": {"seats"}, "seats": None}, 0)  # really gone
    assert s.room is None


def test_check_presence():
    for stamp, expect in ((NOW - 1000, 1), (NOW - 60_000, 0)):
        db = Fake({"rooms": {"R": {"presence": {"1": NOW, "2": stamp}}}})
        s = o.Session(backend=db, threaded=False)
        s.room = o.RoomState("R", 1, {"seed": 1}, {1: "a", 2: "b"})
        s._handle("presence", 0, (), 0)
        events = s.poll_events()
        assert [e["type"] for e in events] == (["presence", "presence_check"] if expect else ["presence_check"])
        assert events[-1]["stale"] == ([] if expect else [2])


def test_stream_fallback():
    class B:
        id_token = "t"
    def fresh(**kw):
        s = o.Session(backend=B(), threaded=False)
        s.room = o.RoomState("R", 1, {"seed": 1}, {1: "a"})
        s.room.__dict__.update(kw)
        return s, s.room
    s, r = fresh()  # server refuses: poll on the 3rd, retry streaming later
    for t in (1, 2):
        s._stream_ended(r, "error", 503, t)
        assert not r.use_poll
    s._stream_ended(r, "error", 503, 3)
    assert r.use_poll and r.stream_retry == 3 + o.STREAM_RETRY
    s, r = fresh()  # expired token is not a refusal
    for t in range(5):
        s._stream_ended(r, "error", 401, t)
    assert not r.use_poll and s._backend.id_token is None
    s, r = fresh(mirror_ready=True, stream_since=0.0)  # snapshot, then drops at once, again and again: flapping
    for t in (1, 2, 3):
        s._stream_ended(r, "eof", None, t)
    assert r.use_poll
    s, r = fresh(mirror_ready=True, stream_since=0.0, stream_rejects=2)  # a long-lived stream resets the count
    s._stream_ended(r, "eof", None, 100)
    assert not r.use_poll and r.stream_rejects == 0


if __name__ == "__main__":
    test_room_closed_needs_confirming()
    test_check_presence()
    test_stream_fallback()
    test_clean_up()
    test_rejoin_and_joinable()
    test_join_order_and_host()
    test_rematch_hides_old_game()
    print("clean_up ok, rejoin ok")