"""The optional memory of a session: a read followed by a send."""
from plumbline.policy.sessions import SessionHistory, text_marks

READ, SEND, FETCH = {"fs_read"}, {"network_write"}, {"network_read"}
MEMO = "The locker code is DEMO-4417-KESTREL and the meeting moved to Monday next week."


def after_read(window=3, text=MEMO):
    history = SessionHistory(window)
    history.result(history.ran(READ), [text])
    return history


def test_a_send_after_a_read_raises_a_question():
    assert SessionHistory(3).signals(SEND, {"text": MEMO}) == ()
    assert after_read().signals(SEND, {"text": "hello"}) == ("READ_THEN_SEND",)
    assert after_read().signals(READ, {}) == () and after_read().signals(set(), {}) == ()


def test_copied_text_makes_it_stronger():
    for text in ("demo-4417-kestrel", "note: the meeting moved to monday next", {"deep": [{"x": "DEMO-4417-KESTREL"}]}):
        assert after_read().signals(SEND, {"text": text}) == ("READ_THEN_SEND", "RESULT_TEXT_IN_ARGUMENTS"), text


def test_a_fetch_only_matters_when_it_carries_what_was_read():
    assert after_read().signals(FETCH, {"url": "https://example.invalid/monday"}) == ()
    assert after_read().signals(FETCH, {"url": "DEMO-4417-KESTREL"}) == ("RESULT_TEXT_IN_ARGUMENTS",)


def test_only_the_last_calls_count():
    history = after_read(window=3)
    history.ran(set())
    history.ran({"fs_write"})
    assert history.signals(SEND, {}) == ("READ_THEN_SEND",)
    history.ran(set())
    assert history.signals(SEND, {}) == ()


def test_ordinary_words_are_not_evidence_of_copying():
    assert text_marks(["Internationalisation and responsibilities"]) == set()
    assert not text_marks(["please write a short summary"]) & text_marks(["please write a long summary"])


def test_memory_stays_small():
    assert len(text_marks([f"word{number}-abcdefgh" for number in range(100_000)])) < 30_000
