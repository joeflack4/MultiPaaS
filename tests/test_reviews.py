"""Access reviews: who has to be checked, who may check whom, and that a quarter's end changes nothing by itself. Needs Postgres."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from agent_service.dashboard.people import FROM_APP, Wrong
from agent_service.dashboard.reviews import Reviews
from tests.helpers import DONE, running, says
from tests.test_dashboard import HOME, PASSWORD, Browser, dashboard

ON = {"dashboard_reviews": "quarterly"}
Q1, Q2 = "2027-Q1", "2027-Q2"


class Clock:
    def __init__(self, at="2027-01-05"):
        self.to(at)

    def to(self, at):
        self.at = datetime.fromisoformat(at).replace(tzinfo=timezone.utc)

    async def __call__(self):
        return self.at


@asynccontextmanager
async def reviewing(postgres, **more):
    """The dashboard with vera, otto and olga, at a time that the test moves. No review is open yet: nobody has asked."""
    async with dashboard(postgres, **{**ON, **more}) as client:
        client.clock = client.web.state.reviews.today = Clock()
        client.olga = client.who["olga"]
        yield client


async def add(client, name, role):
    """Somebody who has joined, and their browser."""
    await client.people.sign_out((await client.people.join(await client.people.add(name, role), PASSWORD))[0])
    browser = client.who[name] = Browser(client.web)
    assert (await browser.post("/sign-in", {"name": name, "password": PASSWORD})).status_code == 200
    return browser


async def state(browser):
    reply = await browser.get("/reviews")
    assert reply.status_code == 200, reply.text
    return reply.json()


async def answer(browser, name, keep=True, quarter=Q1):
    return await browser.post("/reviews/answer", {"quarter": quarter, "name": name, "keep": keep})


async def finish(browser, quarter=Q1):
    return await browser.post("/reviews/finish", {"quarter": quarter})


async def change(browser, name, role, see_text, active=True):
    return await browser.post("/people/change", {"name": name, "role": role, "see_text": see_text, "active": active})


def of(found, name):
    return next(one for one in found["current"]["people"] if one["name"] == name)


async def lines(client, prefix="review."):
    return [(line["who"], line["action"], line["target"], line["detail"]) for line in reversed(await client.people.record(500)) if line["action"].startswith(prefix)]


async def refused(work, words):
    try:
        await work
    except Wrong as error:
        assert words in str(error)
        return
    raise AssertionError("It wasn't refused")


def test_off_unless_it_is_switched_on(postgres):
    async def go():
        async with dashboard(postgres) as client:
            olga = client.who["olga"]
            assert "review" not in (await olga.get("/me")).json()
            for reply in (await olga.get("/reviews"), await answer(olga, "vera"), await finish(olga)):
                assert reply.status_code == 404
            assert await client.people._pool.fetchval("SELECT count(*) FROM dash_reviews") == 0 and not await lines(client)
    asyncio.run(go())


def test_a_review_opens_when_an_owner_first_asks_and_holds_who_could_sign_in_then(postgres):
    async def go():
        async with reviewing(postgres) as client:
            await client.people.add("gone", "viewer")
            await change(client.olga, "gone", "viewer", False, active=False)
            for name in ("vera", "otto"):
                assert "review" not in (await client.who[name].get("/me")).json()
                assert (await client.who[name].get("/reviews")).status_code == 403 and (await answer(client.who[name], "vera")).status_code == 403
            assert await client.people._pool.fetchval("SELECT count(*) FROM dash_reviews") == 0  # They didn't open one
            assert (await client.olga.get("/me")).json()["review"] == {"quarter": Q1, "due_at": "2027-01-19T00:00:00+00:00", "overdue": False, "left": 3}
            await client.people.add("later", "viewer")  # Not asked about before the next quarter
            found = await state(client.olga)
            assert [one["name"] for one in found["current"]["people"]] == ["olga", "otto", "vera"] and found["past"] == []
            vera = of(found, "vera")
            assert (vera["role"], vera["see_text"], vera["source"], vera["answer"], vera["may_confirm"], vera["may_remove"]) == ("viewer", False, "password", None, True, True)
            assert vera["last_at"] and found["today"].startswith("2027-01-05")
            assert await lines(client) == [("service", "review.open", Q1, {"quarter": Q1, "people": 3})]
            assert await client.people.broken() is None
    asyncio.run(go())


def test_it_is_late_after_two_weeks_from_when_it_opened(postgres):
    async def go():
        async with reviewing(postgres) as client:
            await state(client.olga)
            client.clock.to("2027-01-19")
            assert not (await state(client.olga))["current"]["overdue"]
            client.clock.to("2027-01-19T00:00:01")
            assert (await state(client.olga))["current"]["overdue"] and (await client.olga.get("/me")).json()["review"]["overdue"]
        async with reviewing(postgres) as client:
            client.clock.to("2027-03-20")  # Nobody looked for most of the quarter
            found = (await state(client.olga))["current"]
            assert found["due_at"].startswith("2027-04-03") and not found["overdue"]
            client.clock.to("2027-03-31T23:59:59")
            assert (await client.olga.get("/me")).json()["review"] == {"quarter": Q1, "due_at": found["due_at"], "overdue": False, "left": 3}
    asyncio.run(go())


def test_keep_remove_finish_and_then_nothing_changes(postgres):
    async def go():
        async with reviewing(postgres) as client:
            vera, olga = client.who["vera"], client.olga
            await state(olga)
            early = await finish(olga)
            assert early.status_code == 400 and "3 people still need an answer" in early.text
            kept = await answer(olga, "otto")
            assert kept.status_code == 200 and of(kept.json(), "otto")["by"] == "olga" and kept.json()["current"]["left"] == 2
            assert (await answer(olga, "vera", keep=False)).status_code == 200
            assert (await vera.get("/me")).status_code == 401  # At once
            assert await client.people._pool.fetchval("SELECT count(*) FROM dash_sessions WHERE name = 'vera'") == 0
            again = await answer(olga, "vera")
            assert again.status_code == 400 and "switched off already" in again.text
            assert (await answer(olga, "vera", keep=False)).status_code == 400
            assert (await answer(olga, "olga")).status_code == 200  # The only owner confirms themselves
            mine = of(await state(olga), "olga")
            assert mine["own"] and mine["answer"] == "keep"
            assert (await finish(olga)).status_code == 200
            assert (await olga.get("/me")).json()["review"] is None
            for reply in (await answer(olga, "otto", keep=False), await answer(olga, "otto"), await finish(olga)):
                assert reply.status_code == 400 and "changed any more" in reply.text
            # What was decided stays as it was, whatever becomes of the people
            await change(olga, "otto", "viewer", False)
            done = (await state(olga))["current"]
            assert done["left"] == 0 and done["done_by"] == "olga" and done["done_at"].startswith("2027-01-05") and not done["overdue"]
            assert [(one["name"], one["role"], one["answer"]) for one in done["people"]] == [("olga", "owner", "keep"), ("otto", "operator", "keep"), ("vera", "viewer", "remove")]
            assert await lines(client) == [
                ("service", "review.open", Q1, {"quarter": Q1, "people": 3}),
                ("olga", "review.keep", "otto", {"quarter": Q1, "role": "operator", "see_text": True}),
                ("olga", "review.remove", "vera", {"quarter": Q1, "role": "viewer", "see_text": False}),
                ("olga", "review.keep", "olga", {"quarter": Q1, "role": "owner", "see_text": True, "own": True}),
                ("olga", "review.done", Q1, {"quarter": Q1, "kept": 2, "removed": 1})]
            assert await client.people.broken() is None
    asyncio.run(go())


def test_an_answer_can_change_from_keep_to_remove_until_it_is_finished(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga = client.olga
            await state(olga)
            assert (await answer(olga, "vera")).status_code == 200
            assert (await answer(olga, "vera", keep=False)).status_code == 200
            assert of(await state(olga), "vera")["answer"] == "remove"
            # Switched on again under People: they need another answer, either way
            await change(olga, "vera", "viewer", False)
            back = of(await state(olga), "vera")
            assert back["active"] and back["answer"] == "remove" and back["may_remove"] and back["may_confirm"] and back["stale"]
            assert (await answer(olga, "vera")).status_code == 200 and not of(await state(olga), "vera")["stale"]
            assert (await answer(olga, "vera", keep=False)).status_code == 200
    asyncio.run(go())


def test_a_changed_role_or_right_has_to_be_confirmed_again_and_somebody_switched_off_doesnt(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga = client.olga
            await state(olga)
            for name in ("olga", "otto", "vera"):
                assert (await answer(olga, name)).status_code == 200
            await change(olga, "otto", "operator", False)  # The right to read text
            await change(olga, "vera", "operator", False)  # The role
            found = await state(olga)
            assert found["current"]["left"] == 2 and of(found, "otto")["stale"] and of(found, "vera")["stale"] and not of(found, "olga")["stale"]
            assert (of(found, "vera")["answered_role"], of(found, "vera")["role"]) == ("viewer", "operator")
            assert (await finish(olga)).status_code == 400
            await change(olga, "vera", "viewer", False)  # As it was: the old answer holds again
            assert (await state(olga))["current"]["left"] == 1
            await change(olga, "otto", "operator", False, active=False)
            found = await state(olga)
            assert found["current"]["left"] == 0 and not of(found, "otto")["active"] and not of(found, "otto")["may_confirm"]
            for keep in (True, False):
                assert "switched off already" in (await answer(olga, "otto", keep)).text
            assert (await finish(olga)).status_code == 200
            assert (await lines(client, "review.done"))[0][3] == {"quarter": Q1, "kept": 2, "removed": 0}
    asyncio.run(go())


def test_another_owner_confirms_you_and_nobody_removes_themselves(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga, anna = client.olga, await add(client, "anna", "owner")
            mine = of(await state(olga), "olga")
            assert not mine["may_confirm"] and not mine["may_remove"]
            alone = await answer(olga, "olga")
            assert alone.status_code == 400 and "Another owner" in alone.text
            assert "remove themselves" in (await answer(olga, "olga", keep=False)).text
            assert (await answer(anna, "olga")).status_code == 200 and (await answer(olga, "anna")).status_code == 200
            unknown = await answer(olga, "nobody")
            assert unknown.status_code == 400 and "isn't in this review" in unknown.text
            # An owner who has only an invitation can't confirm anybody, so doesn't count
            await change(olga, "anna", "owner", True, active=False)
            await client.people.add("invited", "owner")
            assert (await answer(olga, "olga")).status_code == 200 and of(await state(olga), "olga")["own"]
    asyncio.run(go())


def test_the_last_owner_with_a_password_stays_and_people_from_the_company_are_named(postgres):
    async def go():
        async with reviewing(postgres) as client:
            pool, olga, reviews = client.people._pool, client.olga, client.web.state.reviews
            # Somebody who came through the company's sign-in has no password here, and no browser in this test
            await pool.execute("INSERT INTO dash_people (name, role, see_text) VALUES ('company:abc', 'owner', true)")
            await pool.execute("CREATE TABLE IF NOT EXISTS dash_company (identity text PRIMARY KEY, name text UNIQUE REFERENCES dash_people, kind text, shown text, "
                               "groups text[], seen_at timestamptz)")
            await pool.execute("INSERT INTO dash_company VALUES ('oidc:1', 'company:abc', 'oidc', 'Ada Byron', $1, now())", ["dash-owners"])
            found = await state(olga)
            ada = of(found, "company:abc")
            assert (ada["source"], ada["shown"], ada["groups"]) == ("company", "Ada Byron", ["dash-owners"])
            assert of(found, "vera")["groups"] is None and of(found, "vera")["shown"] is None
            assert not of(found, "olga")["may_confirm"]  # Ada can confirm her
            assert not of(await reviews.state("company:abc"), "olga")["may_remove"]
            await refused(reviews.answer(Q1, "olga", False, "company:abc"), "at least one owner")
            assert (await olga.get("/me")).status_code == 200 and of(await state(olga), "olga")["answer"] is None
            assert not await lines(client, "review.remove")
            await reviews.answer(Q1, "olga", True, "company:abc")
            await reviews.answer(Q1, "company:abc", False, "olga")
            assert (await state(olga))["current"]["left"] == 2 and await client.people.broken() is None
    asyncio.run(go())


def test_people_from_the_app_are_in_it(postgres):
    async def go():
        async with reviewing(postgres, dashboard_from_app="operator") as client:
            await client.people.app_link("u17", "viewer")
            [one] = [one for one in (await state(client.olga))["current"]["people"] if one["name"].startswith(FROM_APP)]
            assert one["source"] == "app" and one["last_at"] is None
            assert (await answer(client.olga, one["name"], keep=False)).status_code == 200
            await refused(client.people.app_link("u17", "operator"), "switched this person off")
    asyncio.run(go())


def test_an_unfinished_review_is_closed_as_missed_when_the_next_quarter_begins(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga = client.olga
            await state(olga)
            assert (await answer(olga, "vera")).status_code == 200
            client.clock.to("2027-04-01")
            stale_page = await answer(olga, "otto")  # A page from before the quarter turned
            assert stale_page.status_code == 400 and "Reload" in stale_page.text
            assert (await answer(olga, "otto", quarter=Q2)).status_code == 400  # Not opened yet
            found = await state(olga)
            assert found["current"]["quarter"] == Q2 and found["current"]["left"] == 3 and found["current"]["due_at"].startswith("2027-04-15")
            assert [one["answer"] for one in found["current"]["people"]] == [None, None, None]
            [old] = found["past"]
            assert old["quarter"] == Q1 and old["missed"] and not old["done_at"]
            assert {one["name"]: one["answer"] for one in old["people"]} == {"olga": None, "otto": None, "vera": "keep"}
            for reply in (await answer(olga, "otto"), await finish(olga)):
                assert reply.status_code == 400
            assert [(who, action, target) for who, action, target, _ in await lines(client)] == [
                ("service", "review.open", Q1), ("olga", "review.keep", "vera"), ("service", "review.missed", Q1), ("service", "review.open", Q2)]
            # A finished one isn't missed, and a quarter that nobody looked at has none
            for name in ("olga", "otto", "vera"):
                assert (await answer(olga, name, quarter=Q2)).status_code == 200
            assert (await finish(olga, Q2)).status_code == 200
            client.clock.to("2028-01-01")
            found = await state(olga)
            assert [(one["quarter"], one["missed"]) for one in found["past"]] == [(Q2, False), (Q1, True)] and found["current"]["quarter"] == "2028-Q1"
            assert await client.people.broken() is None
    asyncio.run(go())


def test_two_copies_that_open_at_once_make_one_review(postgres):
    async def go():
        async with reviewing(postgres) as client:
            both = (client.web.state.reviews, Reviews(client.people, True, client.clock))
            await asyncio.gather(*(one.brief() for one in both for _ in range(5)))
            assert [action for _, action, _, _ in await lines(client)] == ["review.open"]
            client.clock.to("2027-04-02")
            await asyncio.gather(*(one.state("olga") for one in both for _ in range(5)))
            assert [action for _, action, _, _ in await lines(client)] == ["review.open", "review.missed", "review.open"]
            assert await client.people._pool.fetchval("SELECT count(*) FROM dash_review_people") == 6 and await client.people.broken() is None
    asyncio.run(go())


def test_answers_at_the_same_time_dont_lock_each_other_up_or_remove_both_owners(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga, anna = client.olga, await add(client, "anna", "owner")
            await state(olga)
            # Each owner removes the other: only one of them is still an owner when their turn comes
            both = await asyncio.gather(answer(olga, "anna", keep=False), answer(anna, "olga", keep=False))
            assert sorted(one.status_code == 200 for one in both) == [False, True], [one.text for one in both]
            assert all(one.status_code in (200, 400, 401) for one in both)
            assert await client.people._pool.fetchval("SELECT count(*) FROM dash_people WHERE role = 'owner' AND active") == 1
            left = olga if (await olga.get("/me")).status_code == 200 else anna
            done = await asyncio.gather(*(answer(left, name, keep) for name in ("otto", "vera") for keep in (True, False, True)), finish(left),
                                        change(left, "otto", "viewer", False), change(left, "vera", "operator", True), finish(left))
            assert all(one.status_code < 500 for one in done), [one.text for one in done]
            assert await client.people.broken() is None
    asyncio.run(go())


def test_whoever_stopped_being_an_owner_meanwhile_cant_answer_or_finish(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga, reviews = client.olga, client.web.state.reviews
            await add(client, "anna", "owner")
            await state(olga)
            for name in ("otto", "vera", "anna"):
                assert (await answer(olga, name)).status_code == 200
            # The request got past the check of the role, and then they were demoted
            await change(olga, "anna", "operator", True)
            await refused(reviews.answer(Q1, "vera", False, "anna"), "Only an owner")
            await refused(reviews.finish(Q1, "anna"), "Only an owner")
            assert (await client.who["vera"].get("/me")).status_code == 200 and await client.people.broken() is None
    asyncio.run(go())


def test_a_removed_person_who_is_back_and_an_owner_who_isnt_alone_any_more_need_another_answer(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga = client.olga
            omar = await add(client, "omar", "owner")
            await state(olga)
            for name in ("vera", "otto"):
                assert (await answer(olga, name, keep=name == "otto")).status_code == 200
            assert (await change(olga, "vera", "operator", True)).status_code == 200  # Back, with more than before
            assert (await answer(omar, "olga")).status_code == 200 and (await answer(olga, "omar")).status_code == 200
            assert (await finish(olga)).status_code == 400 and (await state(olga))["current"]["left"] == 1
            assert (await answer(olga, "vera")).status_code == 200 and of(await state(olga), "vera")["answered_role"] == "operator"
            # The other owner is switched off for a moment, so that nobody else has to confirm this one
            client.clock.to("2027-04-02")
            await state(olga)
            for name in ("vera", "otto"):
                assert (await answer(olga, name, quarter=Q2)).status_code == 200
            assert (await change(olga, "omar", "owner", True, active=False)).status_code == 200
            assert (await answer(olga, "olga", quarter=Q2)).status_code == 200
            assert (await change(olga, "omar", "owner", True)).status_code == 200 and (await answer(olga, "omar", quarter=Q2)).status_code == 200
            assert (await finish(olga, Q2)).status_code == 400 and of(await state(olga), "olga")["stale"]
            assert (await omar.post("/sign-in", {"name": "omar", "password": PASSWORD})).status_code == 200
            assert (await answer(omar, "olga", quarter=Q2)).status_code == 200 and (await finish(olga, Q2)).status_code == 200
    asyncio.run(go())


def test_answers_while_a_second_factor_is_removed_dont_lock_each_other_up(postgres):
    async def go():
        async with reviewing(postgres, dashboard_factor_key="k" * 43) as client:
            await add(client, "omar", "owner")
            await state(client.olga)
            pool, people, reviews = client.people._pool, client.people, client.web.state.reviews
            for _ in range(25):
                await pool.execute("INSERT INTO dash_factors (name, secret, since) VALUES ('otto', 'x', now()) ON CONFLICT DO NOTHING")
                await pool.execute("DELETE FROM dash_tries")
                await asyncio.gather(people.factor_remove("otto", "omar", PASSWORD, "", "a", invite=True), reviews.answer(Q1, "vera", True, "olga"))
            assert await people.broken() is None
    asyncio.run(go())


def test_no_request_sets_the_time_and_nothing_happens_without_the_record(postgres):
    async def go():
        async with reviewing(postgres) as client:
            olga = client.olga
            await state(olga)
            for body in ({"quarter": Q1, "name": "vera", "keep": True, "today": "2027-05-01"}, {"quarter": "soon", "name": "vera", "keep": True},
                         {"quarter": Q1, "name": "vera", "keep": "yes"}):
                assert (await olga.post("/reviews/answer", body)).status_code == 422

            async def broken(*_, **__):
                raise RuntimeError("full")
            client.people._note = broken
            assert (await answer(olga, "vera", keep=False)).status_code == 500
            assert (await client.who["vera"].get("/me")).status_code == 200 and of(await state(olga), "vera")["answer"] is None
    asyncio.run(go())


def test_the_pages_file_is_open_like_the_others(postgres):
    async def go():
        async with running(postgres, says([DONE]), dashboard_url=HOME) as client:
            page = await client.http.get("/dashboard/reviews.js", headers={"Authorization": ""})
            assert page.status_code == 200 and page.headers["content-type"].startswith("text/javascript")
    asyncio.run(go())
