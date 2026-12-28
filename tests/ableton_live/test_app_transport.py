"""AppTransport: the lab names its set on every move."""

from zpkt.ableton_live.app_transport import AppTransport


def test_a_lab_transport_names_its_set_on_every_move_but_not_on_a_read():
    sent = []

    class Client:
        who = "agent"

        def submit(self, kind, args, group=None):
            sent.append((kind, dict(args)))
            return 200, {"reply": {"status": "ok", "result": 1}}

        def up(self):
            return True

    t = AppTransport("agent", client=Client(), expect_set="lab_duck_01")
    t.execute("song.tempo = 150")
    t.execute("result = song.tempo")
    assert sent[0] == ("live.run", {"code": "song.tempo = 150", "expect_set": "lab_duck_01"})
    assert sent[1][0] == "live.read" and "expect_set" not in sent[1][1]
