"""The part's routes, under /v1/help (docs/help.md). The app's server calls them, never a browser."""
import asyncio
import logging
from pathlib import Path as File
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, ValidationError, field_validator, model_validator

from agent_service.help import config, embed
from agent_service.help.agents import ANSWERS, REPLIES, HelpTools, make
from agent_service.help.docs import MODES, Docs
from agent_service.help.questions import Questions, kept, view
from multipaas.engine.agents import AgentSpec
from multipaas.engine.api import ID, MAX_HISTORY, MAX_TURNS, RUN_ID, StartRun, Turn
from multipaas.engine.calls import NOT_TEXT, ToolCaller
from multipaas.engine.runner import Service

logger = logging.getLogger(__name__)
STATIC = File(__file__).resolve().parent / "static"
FILES = ("widget.js", "desk.js", "pages.js", "markdown.js")
Name = Annotated[str, StringConstraints(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$")]  # A person's name or id


class Help:
    """The part, as the service holds it: its agents, its search tool, the documents and the questions."""

    def __init__(self, settings: Any, embedder: Any = None, schema: str = "help") -> None:
        assert settings.help_file
        self.settings = settings
        self.file = config.load(settings.help_file)
        url = settings.help_embedding_url or ("mock" if settings.model == "mock" else embed.URL)
        key = settings.model_api_key.get_secret_value() if settings.model_api_key else None
        self.embedder = embedder or (embed.Mock() if url == "mock" else embed.Hosted(url, key))
        self.docs = Docs(self.embedder, schema)
        self.agents = make(self.file, settings.help_prompt)
        self.search: Optional[HelpTools] = None
        self.questions: Questions
        self.service: Service
        self._tasks: set = set()

    def add_to(self, agents: Dict[str, AgentSpec]) -> Dict[str, AgentSpec]:
        if taken := set(agents) & set(self.agents):
            raise ValueError(f"The agents file can't have {', '.join(sorted(taken))}: the help assistant makes them")
        return {**agents, **self.agents}

    def tools(self, inner: ToolCaller) -> HelpTools:
        self.search = HelpTools(inner, self.docs)
        return self.search

    async def open(self, service: Service) -> None:
        self.service = service
        pool = getattr(service.store, "_pool", None)
        own, its = self.settings.help_database_url, self.settings.database_url
        address = own.get_secret_value() if own else None
        if address and (not its or address != its.get_secret_value()):
            await self.docs.open(address)
        else:
            await self.docs.open(pool=pool)
        limits = service.settings
        self.questions = Questions(pool, self.file, self.settings.help_file.parent, self.docs, self.settings.help_per_user_per_hour,
                                   limits.keep_text_days, limits.keep_facts_days)
        await self.questions.open()
        service.text_deleted.append(self.questions.scrub)
        self._spawn(self._embed_missing())

    async def close(self) -> None:
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=6)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.docs.close()
        await self.embedder.close()

    def _spawn(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _embed_missing(self) -> None:
        try:
            await self.docs.embed_missing()
        except Exception as error:
            logger.warning("The documents' vectors weren't made: %s", type(error).__name__)

    async def settle(self, row: Any) -> None:
        if row["doc"]["status"] != "working":
            return
        run = await self.service.store.get(row["org_id"], row["run_id"]) if row["run_id"] else None
        scores = self.search.scores if self.search else {}
        await self.questions.settle(row, run, scores.get(row["run_id"], {}))
        if run and run["status"] not in ("running", "waiting_for_approval"):
            scores.pop(row["run_id"], None)

    async def _follow(self, org: str, id: str, run: str) -> None:
        """So that the question is complete also when nobody asks again."""
        try:
            await self.service.rest(run, 600)
            if row := await self.questions.get(org, id):
                await self.settle(row)
        except Exception as error:  # A later look settles it
            logger.warning("A question wasn't completed: %s", type(error).__name__)

    async def wait(self, org: str, id: str, seconds: float) -> Any:
        row = await self.questions.get(org, id)
        if row and row["doc"]["status"] == "working":
            if row["run_id"]:
                await self.service.rest(row["run_id"], seconds)
            await self.settle(row)
            row = await self.questions.get(org, id)
        return row

    async def ask(self, org: str, body: "Ask", wait: float) -> Dict[str, Any]:
        row, new = await self.questions.add(org, body.user_id, body.request_id, body.kind, body.question, body.demo)
        if not row:
            raise HTTPException(429, "You have asked a lot in the last hour. Try again later")
        if not new:
            gone = row["scrubbed"]
            if (row["kind"], *(() if gone else (row["user_id"], row["doc"]["question"]))) != (body.kind, *(() if gone else (body.user_id, body.question))):
                raise HTTPException(409, "This request_id was used for another question")
        else:
            try:
                run = await self.service.start(org, body.user_id, REPLIES if body.kind == "reply" else ANSWERS, f"help:{row['id']}", body.question,
                                               [(turn.role, turn.content) for turn in body.history])
            except BaseException:
                await self.questions.remove(row["id"])
                raise
            if not run:
                await self.questions.remove(row["id"])
                raise HTTPException(429, "Too many questions in a minute. Try again shortly")
            await self.questions.started(row["id"], run["id"])
            self._spawn(self._follow(org, row["id"], run["id"]))
        return view(await self.wait(org, row["id"], wait))


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(pattern=ID, description="Made by the app. Sending the same one again returns the same question, and asks nothing")
    user_id: str = Field(pattern=ID, description="Who asks. The app has checked this")
    question: str = Field(min_length=1, max_length=8000)
    kind: Literal["answer", "reply"] = "answer"
    history: List[Turn] = Field([], max_length=MAX_TURNS, description=f"As for a run: at most {MAX_TURNS} messages and {MAX_HISTORY} characters")
    demo: StrictBool = Field(False, description="Made up for a demonstration, and shown as such. An app never passes this on from a browser")

    @model_validator(mode="after")
    def _as_a_run(self) -> "Ask":
        try:
            StartRun(request_id=self.request_id, agent=ANSWERS, user_id=self.user_id, message=self.question, history=self.history)
        except ValidationError:  # Its words would repeat the text
            raise ValueError(f"history has to end with the assistant and have at most {MAX_HISTORY} characters, and no text may hold characters "
                             "that can't be used") from None
        return self


class Rating(BaseModel):
    model_config = ConfigDict(extra="forbid")

    helpful: StrictBool


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["used", "edited", "discarded"]
    text: Optional[str] = Field(None, max_length=16_000)
    by: Name

    @field_validator("text")
    @classmethod
    def _text(cls, value: Optional[str]) -> Optional[str]:
        if value and NOT_TEXT.search(value):
            raise ValueError("has characters that can't be used")
        return value


class Close(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: List[Annotated[str, StringConstraints(pattern=RUN_ID)]] = Field(min_length=1, max_length=1000)
    by: Name


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x20\x7f#?\\][^\x00-\x1f\x7f#?\\]*$")
    title: str = Field(min_length=1, max_length=300)
    url: str = Field(min_length=1, max_length=500, pattern=r"^(/|#|https?://)[^\x00-\x20\x7f]*$")
    markdown: str = Field(max_length=1_000_000)
    parent: Optional[str] = Field(None, max_length=200)
    position: int = Field(0, ge=-1_000_000, le=1_000_000)


class Documents(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: str = Field(min_length=1, max_length=200)
    section_url: str = Field(max_length=300, pattern=r"^(\{url\}|/|https://)[^\x00-\x20\x7f]*$")
    image_url: Optional[str] = Field(None, max_length=300, pattern=r"^(/|https://)[^\x00-\x20\x7f]*$")
    pages: List[Page] = Field(max_length=2000)

    @field_validator("revision")
    @classmethod
    def _revision(cls, value: str) -> str:
        if NOT_TEXT.search(value):
            raise ValueError("has characters that can't be used")
        return value

    @model_validator(mode="after")
    def _fits(self) -> "Documents":
        if len({page.slug.casefold() for page in self.pages}) != len(self.pages):
            raise ValueError("slugs must differ, in more than capitals")
        for page in self.pages:
            if any(NOT_TEXT.search(value) for value in (page.title, page.markdown, page.parent or "")):
                raise ValueError("a page has characters that can't be used")
        return self


def help_routes(running: Any, Org: Any, Wait: Any) -> APIRouter:
    routes = APIRouter(prefix="/v1/help")

    def helping(request: Request) -> Help:
        return request.app.state.help

    Helping = Annotated[Help, Depends(helping)]
    QuestionId = Annotated[str, Path(pattern=RUN_ID)]
    User = Annotated[Optional[str], Header(alias="X-User-Id", pattern=ID, description="If sent, it must be who asked")]

    async def theirs(part: Help, org: str, id: str, user: Optional[str], wait: float = 0) -> Any:
        row = await part.questions.get(org, id)
        if not row or (user is not None and row["user_id"] != user):
            raise HTTPException(404, "No such question")
        if row["run_id"] and not row["scrubbed"]:  # In case its text was deleted and nobody told us
            await part.questions.scrub([row["run_id"]])
        return await part.wait(org, id, wait)

    @routes.get("/config", summary="What the robot shows")
    async def config_(part: Helping) -> Dict[str, Any]:
        file = part.file
        return {"app": file.app, "greeting": file.greeting, "suggestions": file.suggestions,
                "samples": [sample.model_dump() for sample in file.samples], "docs": await part.docs.status()}

    @routes.get("/static/{file}", summary="The pages' code", response_class=Response)
    async def static(file: str):
        if file not in FILES or not (STATIC / file).is_file():
            raise HTTPException(404, "No such file")
        return Response((STATIC / file).read_bytes(), media_type="text/javascript", headers={"Cache-Control": "public, max-age=300"})

    @routes.get("/search", summary="Search the documentation, without a language model")
    async def search(part: Helping, q: Annotated[str, Query(min_length=1, max_length=2000)],
                     limit: Annotated[int, Query(ge=1, le=20)] = 6, mode: Literal[MODES] = "both") -> Dict[str, Any]:
        return {"results": await part.docs.search(NOT_TEXT.sub("", q), mode, limit)}

    @routes.get("/articles", summary="The documentation's pages")
    async def articles(part: Helping) -> Dict[str, Any]:
        return {"articles": await part.docs.articles()}

    @routes.get("/articles/{slug:path}", summary="One page")
    async def article(slug: str, part: Helping) -> Dict[str, Any]:
        found = await part.docs.article(NOT_TEXT.sub("", slug))
        if not found:
            raise HTTPException(404, "No such page")
        return found

    @routes.post("/questions", summary="Ask, or have a reply drafted")
    async def ask(body: Ask, org: Org, part: Helping, wait: Wait = 0) -> Dict[str, Any]:
        return await part.ask(org, body, wait)

    @routes.get("/questions/{id}", summary="One question")
    async def one(id: QuestionId, org: Org, part: Helping, user: User = None, wait: Wait = 0) -> Dict[str, Any]:
        return view(await theirs(part, org, id, user, wait))

    @routes.post("/questions/{id}/rating", summary="Was the answer helpful?")
    async def rate(id: QuestionId, body: Rating, org: Org, part: Helping, user: User = None) -> Dict[str, Any]:
        row = await theirs(part, org, id, user)
        if row["doc"]["status"] == "working" or not (row := await part.questions.change(id, helpful=body.helpful)):
            raise HTTPException(409, "This can't be rated")
        return view(row)

    @routes.post("/questions/{id}/decision", summary="What a person did with a draft")
    async def decide(id: QuestionId, body: Decision, org: Org, part: Helping) -> Dict[str, Any]:
        row = await theirs(part, org, id, None)
        doc = row["doc"]
        if row["kind"] != "reply" or row["scrubbed"] or doc["outcome"] not in ("drafted", "not_covered"):
            raise HTTPException(409, "There is no draft to decide about")
        draft, decision = doc["reply_text"] or "", body.decision
        if decision == "edited" and body.text is None:
            raise HTTPException(422, "An edited reply needs its text")
        final = None if decision == "discarded" else draft if body.text is None else body.text
        if decision == "used" and final.strip() != draft.strip():
            decision = "edited"
        row = await part.questions.change(id, decision=decision, final_text=final, decided_by=body.by,
                                          kept=kept(draft, final) if final is not None else None)
        if not row:
            raise HTTPException(409, "There is no draft to decide about")
        return view(row)

    @routes.get("/report", summary="How the help went")
    async def report(org: Org, part: Helping, days: Annotated[int, Query(ge=1, le=365)] = 30) -> Dict[str, Any]:
        await part.questions.scrub()
        for row in await part.questions.working(org):
            await part.settle(row)
        return await part.questions.report(org, days)

    @routes.post("/unanswered/close", summary="These are covered now, or not for us")
    async def close(body: Close, org: Org, part: Helping) -> Dict[str, int]:
        return {"closed": await part.questions.close_unanswered(org, body.ids, body.by)}

    @routes.get("/docs", summary="Which documents are there")
    async def status(part: Helping) -> Dict[str, Any]:
        return await part.docs.status()

    @routes.put("/docs", summary="Replace the documents")
    async def sync(body: Documents, part: Helping) -> Dict[str, Any]:
        return await part.docs.sync(body.model_dump())

    return routes
