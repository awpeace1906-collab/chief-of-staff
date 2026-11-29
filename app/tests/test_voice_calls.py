"""v0.6 voice: voice notes by text, dictation and spoken replies in Talk, and calls through Telnyx TeXML."""

import time
from urllib.parse import urlencode

import httpx
import pytest

from cos import calls, db, sms, speech, store, voice
from test_agent import ToolClaude
from test_sms import OWNER, app, inbound  # noqa: F401  (app is a fixture)

HOOK = "/hooks/sms/telnyx/hook-secret"
CALL = "/hooks/call/telnyx/hook-secret"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def voice_note(sender=OWNER, text="", url="https://media.telnyx.example/v1.amr"):
    body = inbound(text, sender)
    body["data"]["payload"]["media"] = [{"url": url, "content_type": "audio/amr", "size": 1200},
                                        {"url": "https://media.telnyx.example/photo.jpg", "content_type": "image/jpeg"}]
    return body


@pytest.fixture
def heard(app, monkeypatch):  # noqa: F811
    """Fake Whisper and a carrier that also serves MMS media."""
    build, carrier, path = app
    said, fetched = {"text": "Approve number one."}, []
    monkeypatch.setattr(voice, "transcribe", lambda data, suffix=".m4a": fetched.append((data, suffix)) or said["text"])
    plain_call = type(carrier).__call__

    def serve(self, request):
        if request.url.host == "media.telnyx.example":
            return httpx.Response(200, content=b"AMR-AUDIO")
        return plain_call(self, request)
    monkeypatch.setattr(type(carrier), "__call__", serve)
    return build, carrier, path, said, fetched


def add_pending(path, **kw):
    c = db.connect(path)
    try:
        return store.add_proposal(c, {"title": "Add: Dentist", "when": "Tue 3:00 PM", "kind": "board"} | kw)
    finally:
        c.close()


def proposal(path, pid):
    c = db.connect(path)
    try:
        return store.get_proposal(c, pid)
    finally:
        c.close()


# Spoken commands

def test_spoken_commands():
    assert sms.spoken("Approve number one and three.") == "approve 1 and 3"
    assert sms.COMMAND.match(sms.spoken("Decline two."))
    assert sms.COMMAND.match(sms.spoken("approve all"))
    assert not sms.COMMAND.match(sms.spoken("Approve the dentist thing"))
    assert not sms.COMMAND.match(sms.spoken("No, I think the kids should stay home"))


# Voice notes by text

def test_voice_note_command(heard):
    build, carrier, path, said, fetched = heard
    p = add_pending(path)
    with build(ToolClaude()) as c:
        assert c.post(HOOK, json=voice_note()).json() == {"ok": True}
    assert fetched == [(b"AMR-AUDIO", ".amr")]  # only the audio attachment, in memory
    assert proposal(path, p["id"])["status"] in {"approved", "done", "failed"}
    assert carrier.texts[0].startswith("Approved: 1. Add: Dentist")


def test_voice_note_message_is_marked_and_echoed(heard):
    build, carrier, path, said, fetched = heard
    said["text"] = "remind me to book the photos and call the school"
    claude = ToolClaude([("reply", {"text": "Added: book the photos; call the school."})])
    with build(claude) as c:
        c.post(HOOK, json=voice_note())
        thread = c.get("/api/messages").json()
    assert thread[0]["data"] == {"voice": True} and thread[0]["text"] == said["text"]
    assert '"spoken": "voice note"' in claude.calls[0]["messages"][0]["content"]
    assert carrier.texts == ["Heard: “remind me to book the photos and call the school” On it.",
                             "Added: book the photos; call the school."]


def test_voice_notes_from_strangers_are_never_downloaded(heard):
    build, carrier, path, said, fetched = heard
    with build(ToolClaude()) as c:
        c.post(HOOK, json=voice_note(sender="+12125550000"))
        assert c.get("/api/messages").json() == []
    assert fetched == [] and carrier.texts == []


def test_voice_note_without_whisper(heard, monkeypatch):
    build, carrier, path, said, fetched = heard

    def missing(data, suffix=".m4a"):
        raise voice.VoiceUnavailable("no whisper")
    monkeypatch.setattr(voice, "transcribe", missing)
    with build(ToolClaude()) as c:
        c.post(HOOK, json=voice_note())
    assert carrier.texts == ["I got a voice note, but this server can't transcribe yet. Could you type it?"]


def test_media_must_be_https_audio():
    body = voice_note(url="http://media.telnyx.example/v.amr")
    assert sms.audio_media("telnyx", body) == []
    assert sms.audio_media("voipms", voice_note()) == []
    assert sms.audio_media("telnyx", voice_note()) == [{"url": "https://media.telnyx.example/v1.amr", "type": "audio/amr"}]


# Talk: dictation flag and spoken replies

def test_dictated_message_and_speak(app, monkeypatch):  # noqa: F811
    build, carrier, path = app
    with build(ToolClaude()) as c:
        m = c.post("/api/messages", json={"text": "book photos", "voice": True}).json()
        assert m["data"] == {"voice": True}
        assert c.post("/api/messages", json={"text": "typed"}).json()["data"] is None
        monkeypatch.setattr(speech, "model_path", lambda: None)
        assert c.post("/api/voice/speak", json={"text": "hi"}).status_code == 501
        monkeypatch.setattr(speech, "synthesize", lambda text: b"RIFF....WAVE" if text else (_ for _ in ()).throw(ValueError("nothing to say")))
        r = c.post("/api/voice/speak", json={"text": "Hello"})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content.startswith(b"RIFF")
        assert set(c.get("/api/voice").json()) == {"transcribe", "speak"}
        st = c.get("/api/status").json()
        assert set(st["voice"]) == {"transcribe", "speak"} and st["calls"] == {"enabled": False}


def test_plain_speech():
    assert speech.plain("**You owe**\n- Reply to [Ross](https://x.y)\n- Book https://a.b/c") == "You owe. Reply to Ross. Book"


def test_synthesize_uses_piper(monkeypatch, tmp_path):
    class Voice:
        def synthesize_wav(self, text, w):
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(22050)
            w.writeframes(b"\0\0" * 10)
            Voice.said = text
    monkeypatch.setattr(speech, "_load", lambda: Voice())
    assert speech.synthesize("- **Hi** there").startswith(b"RIFF") and Voice.said == "Hi there"
    with pytest.raises(ValueError):
        speech.synthesize("**")


# Calls

@pytest.fixture
def phone(app):  # noqa: F811
    build, carrier, path = app
    c = db.connect(path)
    store.put_setting(c, "calls", {"enabled": True})
    store.put_setting(c, "assistant", {"name": "Juno"})
    store.put_setting(c, "appUrl", "https://cos.example.com")
    c.close()
    calls._calls.clear()
    return build, carrier, path


def post(c, step, **form):
    return c.post(f"{CALL}/{step}", content=urlencode({"CallSid": "CA1", "From": OWNER} | form), headers=FORM)


def test_strangers_and_disabled_calls_are_refused(phone):
    build, carrier, path = phone
    with build(ToolClaude()) as c:
        r = post(c, "start", From="+12125550000")
        assert "only takes calls from its owner" in r.text and "<Hangup/>" in r.text
        assert post(c, "turn", From="+12125550000", SpeechResult="approve all").text.count("Gather") == 0
        assert c.post(f"/hooks/call/telnyx/nope/start", content="CallSid=x", headers=FORM).status_code == 404
        assert c.post(f"{CALL}/explode", content="CallSid=x", headers=FORM).status_code == 404
    conn = db.connect(path)
    store.put_setting(conn, "calls", {"enabled": False})
    conn.close()
    with build(ToolClaude()) as c:
        assert "only takes calls from its owner" in post(c, "start").text


def test_greeting_and_list(phone):
    build, carrier, path = phone
    add_pending(path)
    with build(ToolClaude()) as c:
        r = post(c, "start")
        assert r.headers["content-type"].startswith("application/xml")
        assert "Hi, it's Juno. You have 1 thing waiting for your OK." in r.text
        assert 'action="https://cos.example.com/hooks/call/telnyx/hook-secret/turn"' in r.text
        assert "Number 1: Add: Dentist, Tue 3:00 PM" in post(c, "turn", SpeechResult="What's waiting?").text


def test_spoken_approval_is_read_back_and_needs_yes(phone):
    build, carrier, path = phone
    p = add_pending(path)
    d = add_pending(path, title="Send: Reply to Ross", kind="email",
                    draft={"to": "ross@example.edu", "subject": "Re: spot", "body": "Yes, please hold it."})
    with build(ToolClaude()) as c:
        post(c, "start")
        r = post(c, "turn", SpeechResult="Approve one and two.")
        assert "To check: approve number 1, Add: Dentist" in r.text
        assert "That sends an email to ross@example.edu, saying: Yes, please hold it." in r.text
        assert proposal(path, p["id"])["status"] == "pending"  # nothing yet
        r = post(c, "turn", SpeechResult="No, wait.")
        assert "nothing changed" in r.text and proposal(path, p["id"])["status"] == "pending"
        post(c, "turn", SpeechResult="Approve number one.")
        r = post(c, "turn", SpeechResult="Yes, go ahead.")
        assert "I'm on it" in r.text
        assert proposal(path, p["id"])["status"] in {"approved", "done", "failed"}
        assert proposal(path, d["id"])["status"] == "pending"
        post(c, "status", CallStatus="completed")
    assert carrier.texts and carrier.texts[-1].startswith("After our call:")
    assert "Add: Dentist" in carrier.texts[-1] and "Still waiting for your OK: 1." in carrier.texts[-1]


def test_a_question_is_answered_aloud(phone):
    build, carrier, path = phone
    claude = ToolClaude([("reply", {"text": "**Nothing** due today. Swim is at 5."})])
    with build(claude) as c:
        post(c, "start")
        r = post(c, "turn", SpeechResult="What's due today?")  # the answer is worked out right away (inline runner)
        assert "One moment." in r.text and "/wait</Redirect>" in r.text
        r = post(c, "wait")
        assert "Nothing due today. Swim is at 5. Anything else?" in r.text
        thread = c.get("/api/messages").json()
        assert [(m["from"], m["channel"]) for m in thread] == [("owner", "call"), ("assistant", "call")]
        assert '"spoken": "call"' in claude.calls[0]["messages"][0]["content"]
        assert "Talk soon" in post(c, "turn", SpeechResult="That's all, thanks.").text
        post(c, "status", CallStatus="completed")
    assert carrier.texts == ["Thanks for the call. I answered 1 question.\nNothing else is waiting for your OK."]


def test_slow_answers_go_by_text(phone, monkeypatch):
    build, carrier, path = phone
    st = calls.state("CA1")
    st.update(waiting="m-1", asked=time.time())
    conn = db.connect(path)
    xml, job = calls.wait(conn, "CA1", "https://x")
    assert "<Pause" in xml and job is None
    st["asked"] = time.time() - calls.WAIT_SECONDS - 1
    xml, job = calls.wait(conn, "CA1", "https://x")
    assert "I'll text you the answer" in xml and st["textReply"]
    st.update(reply="Word. " * 300, waiting="m-2")
    xml, job = calls.wait(conn, "CA1", "https://x")
    assert "I'll text you the rest." in xml and job[0] == "text"
    conn.close()


def test_call_webhooks_check_the_signature(phone, monkeypatch):
    build, carrier, path = phone
    monkeypatch.setenv("TELNYX_PUBLIC_KEY", "bm90LWEta2V5")
    with build(ToolClaude()) as c:
        assert post(c, "start").status_code == 403
