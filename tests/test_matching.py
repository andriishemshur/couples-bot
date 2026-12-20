from bot.matching import Profile, Topic, pick_top, score, target_areas, update_want


def make_pair():
    a = Profile(1, "A", want={"space": 1.0}, can=["food", "history"], prep_level=1)
    b = Profile(2, "B", want={"food": 1.5, "art": 1.0}, can=["space"], prep_level=2)
    return a, b


def test_target_areas_intersection():
    a, b = make_pair()
    # A рассказывает B: B хочет food и art, A умеет food
    assert target_areas(a, b) == ["food"]


def test_target_areas_fallback_to_listener_wants():
    a = Profile(1, want={"space": 1.0}, can=["sport"])
    b = Profile(2, want={"art": 2.0, "food": 1.0}, can=["space"])
    assert target_areas(a, b) == ["art", "food"]


def test_score_prefers_listener_interest_and_level():
    a, b = make_pair()
    good = Topic("Почему острое жжётся", "food", level=1)
    off_level = Topic("История пиццы", "food", level=3)
    boring = Topic("Как работает микроволновка", "things", level=1)
    assert score(good, a, b, set(), set()) > score(off_level, a, b, set(), set())
    assert score(good, a, b, set(), set()) > score(boring, a, b, set(), set())


def test_used_and_taboo_topics_score_zero():
    a, b = make_pair()
    b.taboo = ["алкоголь"]
    used = Topic("Почему острое жжётся", "food")
    taboo = Topic("История алкоголя в Чехии", "food")
    assert score(used, a, b, {"почему острое жжётся"}, set()) == 0
    assert score(taboo, a, b, set(), set()) == 0


def test_pick_top_returns_three_unique_with_variety():
    a, b = make_pair()
    cands = [
        Topic("Тема 1", "food"), Topic("тема 1", "food"), Topic("Тема 2", "food"),
        Topic("Тема 3", "art"), Topic("Тема 4", "food"), Topic("Тема 5", "things"),
    ]
    top = pick_top(cands, a, b)
    titles = [t.title.lower() for t in top]
    assert len(top) == 3 and len(set(titles)) == 3
    assert {"food", "art"} <= {t.area for t in top}


def test_update_want():
    want = {"food": 1.0}
    assert update_want(want, "food", 5, True)["food"] == 1.5
    assert update_want(want, "food", 1, False)["food"] == 0.8
    assert update_want(want, "space", 4, True)["space"] == 0.9  # новая область
    assert "space" not in update_want(want, "space", 2, False)
    assert want == {"food": 1.0}  # исходный словарь не меняется


def test_subarea_bonus():
    from bot.matching import Profile, Topic, score
    speaker = Profile(1, want={"food": 1.0}, can=["space"])
    listener = Profile(2, want={"space": 1.0}, can=["food"], subs=["planets"])
    planets = Topic("Про планеты", "space", 1, sub="planets")
    stars = Topic("Про звёзды", "space", 1, sub="stars")
    assert score(planets, speaker, listener, set(), set()) > score(stars, speaker, listener, set(), set())
