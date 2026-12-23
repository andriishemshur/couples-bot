import asyncio
import json
import random
from types import SimpleNamespace

from bot.matching import Profile
from bot.topics import (
    ClaudeTopicGenerator,
    bank_candidates,
    get_candidates,
    parse_topics,
)

A = Profile(1, want={"space": 1.0}, can=["food"])
B = Profile(2, want={"food": 1.0}, can=["space"])


def test_bank_covers_target_area():
    cands = bank_candidates(A, B, random.Random(1))
    assert any(t.area == "food" for t in cands)


def test_parse_topics_drops_bad_items():
    text = json.dumps({"topics": [
        {"title": "Хорошая тема", "area": "food", "level": 2, "teaser": "про еду"},
        {"title": "Плохая область", "area": "nope", "level": 1, "teaser": ""},
        {"title": "", "area": "food", "level": 1, "teaser": ""},
        {"area": "food"},
    ]})
    topics = parse_topics(text)
    assert [t.title for t in topics] == ["Хорошая тема"]
    assert parse_topics("не json") == []


class FakeMessages:
    def __init__(self, payload=None, fail=False):
        self.payload, self.fail, self.kwargs = payload, fail, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.fail:
            raise RuntimeError("network")
        block = SimpleNamespace(type="text", text=json.dumps(self.payload))
        return SimpleNamespace(stop_reason="end_turn", content=[block], model=kwargs["model"],
                               usage=SimpleNamespace(input_tokens=900, output_tokens=700))


def fake_client(messages):
    return SimpleNamespace(beta=SimpleNamespace(messages=messages))


def test_claude_generator_request_and_parse():
    items = [{"title": f"Тема {i}", "area": "food", "level": 1, "teaser": "?"} for i in range(8)]
    msgs = FakeMessages({"topics": items})
    gen = ClaudeTopicGenerator(client=fake_client(msgs))
    topics = asyncio.run(get_candidates(A, B, [], gen))
    assert len(topics) == 8  # хватило тем от Claude, банк не нужен
    assert msgs.kwargs["model"] == "claude-opus-5-5"
    assert msgs.kwargs["output_config"]["format"]["type"] == "json_schema"


def test_generator_failure_falls_back_to_bank():
    gen = ClaudeTopicGenerator(client=fake_client(FakeMessages(fail=True)))
    topics = asyncio.run(get_candidates(A, B, [], gen))
    assert len(topics) >= 3


def test_claude_usage_logged_per_pair(tmp_path):
    from bot.db import Database

    db = Database(str(tmp_path / "t.db"))
    items = [{"title": f"Тема {i}", "area": "food", "level": 1, "teaser": "?"} for i in range(8)]
    gen = ClaudeTopicGenerator(client=fake_client(FakeMessages({"topics": items})), db=db)
    asyncio.run(get_candidates(A, B, [], gen, pair_id=7))
    row = db.conn.execute("SELECT pair_id, data FROM events WHERE name = 'claude_call'").fetchone()
    assert row["pair_id"] == 7
    assert json.loads(row["data"]) == {"kind": "topics", "model": "claude-opus-5-5",
                                       "input_tokens": 900, "output_tokens": 700}


def test_bank_topics_in_speaker_language():
    cands = bank_candidates(A, B, random.Random(1), lang="cs")
    assert len(cands) >= 60  # вся область «еда» плюс пара случайных
    from bot import banks
    cs_titles = {t["title"]["cs"] for t in banks.topics()}
    assert all(t.title in cs_titles for t in cands)
    assert all(t.teaser and t.sub for t in cands)


def test_banks_are_valid():
    from bot import banks
    assert banks.check_topics(banks.topics()) == []
    assert banks.check_questions(banks.questions()) == []


def test_bank_question_fresh_and_without_taboo():
    from bot.services import bank_question
    rng = random.Random(3)
    q = bank_question(["ru", "uk"], ["food"], [], [], rng)
    assert set(q) == {"ru", "uk"}
    # всё, что уже было, и всё с табу-словом не попадается
    from bot import banks
    from bot.catalog import QUESTION_BANK
    recent = [item["ru"] for item in banks.questions()[:-1] + QUESTION_BANK]
    assert bank_question(["ru"], [], [], recent, rng)["ru"] == banks.questions()[-1]["ru"]
    for _ in range(50):
        text = bank_question(["ru"], [], ["детств"], [], rng)["ru"]
        assert "детств" not in text.lower()


def test_bank_skips_used_topic_in_any_language():
    from bot import banks
    food = [t for t in banks.topics() if t["area"] == "food"]
    used = [t["title"]["ru"] for t in food]  # всё про еду уже рассказывали по-русски
    cands = bank_candidates(A, B, random.Random(1), lang="en", exclude=used)
    en_used = {t["title"]["en"] for t in food}
    assert not any(t.title in en_used for t in cands)
