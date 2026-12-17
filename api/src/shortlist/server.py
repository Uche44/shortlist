"""FastAPI app. Run with: uvicorn shortlist.server:app"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from bson import ObjectId
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase

from shortlist import ai, auth, crypto, db, details, monid, monid_service, usage
from shortlist.monid_service import endpoint_name

MAX_CV_BYTES = 5 * 1024 * 1024

Goal = Literal["job", "sell", "meet"]


# --- dependencies (overridden in tests) ------------------------------------


def get_db() -> AsyncDatabase:
    return db.database()


_verifier: auth.ClerkVerifier | None = None


def get_verifier() -> auth.ClerkVerifier:
    global _verifier
    if _verifier is None:
        _verifier = auth.ClerkVerifier(auth.ClerkSettings.from_env())
    return _verifier


async def current_user(
    request: Request,
    database: Annotated[AsyncDatabase, Depends(get_db)],
    verifier: Annotated[auth.ClerkVerifier, Depends(get_verifier)],
) -> dict[str, Any]:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in first")
    try:
        clerk_id = await verifier.verify(token)
    except auth.AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from None
    now = datetime.now(UTC)
    return await database.users.find_one_and_update(
        {"clerk_id": clerk_id},
        {"$setOnInsert": {"clerk_id": clerk_id, "created_at": now, "goal": None, "goal_details": "", "writing_style": "", "never_mention": []}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )


DB = Annotated[AsyncDatabase, Depends(get_db)]
User = Annotated[dict[str, Any], Depends(current_user)]


def scoped(database: DB, user: User) -> db.Scoped:
    return db.Scoped(database, user["_id"])


Scope = Annotated[db.Scoped, Depends(scoped)]


# --- app -----------------------------------------------------------------


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Fail at startup, not on the first request, when settings are missing.
    get_verifier()
    crypto.check_secret()
    await db.ensure_indexes(db.database())
    yield
    await db.close()


def create_app(*, lifespan_enabled: bool = True) -> FastAPI:
    app = FastAPI(title="Shortlist API", lifespan=lifespan if lifespan_enabled else None)

    from shortlist import config

    origins = [o.strip() for o in (config.env("CLERK_AUTHORIZED_PARTIES") or "").split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["authorization", "content-type"],
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default echoes the submitted input, which could be a Monid key (rule 2).
        errors = [{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    app.include_router(_routes())
    return app


def _routes():
    from fastapi import APIRouter

    r = APIRouter()

    @r.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    # --- me ---

    class MeOut(BaseModel):
        goal: Goal | None
        goal_details: str
        writing_style: str
        never_mention: list[str]
        has_monid_key: bool
        usage: dict[str, dict[str, int]]

    @r.get("/me")
    async def me(user: User, database: DB) -> MeOut:
        used = await usage.used_today(database, user["_id"])
        limits = {endpoint_name(e): usage.MONID_DAILY_LIMIT for e in sorted(monid.DAILY_LIMITED)}
        limits[usage.AI] = usage.ai_daily_cap()
        return MeOut(
            goal=user.get("goal"),
            goal_details=user.get("goal_details", ""),
            writing_style=user.get("writing_style", ""),
            never_mention=user.get("never_mention", []),
            has_monid_key=bool(user.get("monid_key_encrypted")),
            usage={name: {"used": used.get(name, 0), "limit": limit} for name, limit in limits.items()},
        )

    class MeIn(BaseModel):
        goal: Goal | None = None
        goal_details: str | None = Field(None, max_length=2000)
        writing_style: str | None = Field(None, max_length=4000)
        never_mention: list[Annotated[str, Field(max_length=200)]] | None = Field(None, max_length=50)

    @r.patch("/me", status_code=204)
    async def update_me(body: MeIn, user: User, database: DB) -> Response:
        changes = body.model_dump(exclude_none=True)
        if changes:
            await database.users.update_one({"_id": user["_id"]}, {"$set": changes})
        return Response(status_code=204)

    @r.delete("/me", status_code=204)
    async def delete_me(user: User, database: DB) -> Response:
        """Rule 6: really deletes. The Clerk account is deleted separately by the web app."""
        for name in db.USER_COLLECTIONS:
            await database[name].delete_many({"user_id": user["_id"]})
        await database.users.delete_one({"_id": user["_id"]})
        return Response(status_code=204)

    # --- monid key ---

    class KeyIn(BaseModel):
        key: str = Field(min_length=12, max_length=200)

    @r.put("/me/monid-key", status_code=204)
    async def set_monid_key(body: KeyIn, user: User, database: DB) -> Response:
        key = body.key.strip()
        if not key.startswith("monid_live_"):
            raise HTTPException(422, "That doesn't look like a Monid key. It should start with monid_live_.")
        try:
            await _check_key(key)
        except monid.KeyRejected:
            raise HTTPException(422, "Monid didn't accept that key. Check it and try again.") from None
        except monid.MonidError:
            raise HTTPException(503, "Couldn't reach Monid to check the key. Try again shortly.") from None
        encrypted = crypto.encrypt(key, str(user["_id"]))
        await database.users.update_one({"_id": user["_id"]}, {"$set": {"monid_key_encrypted": encrypted}})
        return Response(status_code=204)

    @r.delete("/me/monid-key", status_code=204)
    async def delete_monid_key(user: User, database: DB) -> Response:
        await database.users.update_one({"_id": user["_id"]}, {"$unset": {"monid_key_encrypted": ""}})
        return Response(status_code=204)

    # --- details and facts (screens 2 and 3) ---

    class ReadOut(BaseModel):
        added: int
        conflicts: int
        notes: list[str]

    @r.post("/me/details")
    async def read_my_details(
        user: User,
        database: DB,
        cv: UploadFile | None = File(None),
        linkedin_url: str = Form(""),
        links: list[str] = Form([]),
        samples: list[str] = Form([]),
    ) -> ReadOut:
        cv_bytes = None
        if cv is not None and cv.filename:
            if not cv.filename.lower().endswith((".pdf", ".docx")):
                raise HTTPException(422, "The CV must be a PDF or Word (.docx) file.")
            cv_bytes = await cv.read(MAX_CV_BYTES + 1)
            if len(cv_bytes) > MAX_CV_BYTES:
                raise HTTPException(422, "The CV is over 5 MB.")
        profile = None
        if linkedin_url.strip():
            profile = details.normalize_linkedin_url(linkedin_url)
            if not profile:
                raise HTTPException(422, "That doesn't look like a LinkedIn profile link (linkedin.com/in/...).")
        clean_links = []
        for link in links:
            if link.strip():
                url = details.normalize_link(link)
                if not url:
                    raise HTTPException(422, f"That isn't a web link: {link[:80]}")
                clean_links.append(url)
        clean_samples = [s.strip()[:3000] for s in samples if s.strip()][:3]
        if not (cv_bytes or profile or clean_links or clean_samples):
            raise HTTPException(422, "Add at least one thing to read.")
        try:
            result = await details.read_details(
                database, user["_id"], cv_name=cv.filename if cv else None, cv_bytes=cv_bytes,
                linkedin_url=profile, links=clean_links, samples=clean_samples,
            )
        except monid_service.NoMonidKey:
            raise HTTPException(409, "Connect your Monid key first.") from None
        except monid_service.DailyLimitReached:
            raise HTTPException(429, "Today's free profile calls are used up. Try again tomorrow.") from None
        except details.AICapReached:
            raise HTTPException(429, "You've reached today's AI limit. Try again tomorrow.") from None
        except ai.AIError:
            raise HTTPException(502, "The AI couldn't read your details just now. Try again in a minute.") from None
        except monid.MonidError:
            raise HTTPException(502, "Monid couldn't be reached. Try again in a minute.") from None
        return ReadOut(added=result.added, conflicts=result.conflicts, notes=result.notes)

    class SourceOut(BaseModel):
        label: str

    class OptionOut(BaseModel):
        text: str
        sources: list[SourceOut]

    class ConflictOut(BaseModel):
        question: str
        options: list[OptionOut]

    class FactOut(BaseModel):
        id: str
        category: Literal["work", "project", "skill"]
        text: str
        sources: list[SourceOut]
        confirmed: bool
        conflict: ConflictOut | None

    def fact_out(d: dict[str, Any]) -> FactOut:
        return FactOut(
            id=str(d["_id"]), category=d["category"], text=d["text"],
            sources=[SourceOut(label=s["label"]) for s in d.get("sources", [])],
            confirmed=d.get("confirmed", False), conflict=d.get("conflict"),
        )

    @r.get("/me/facts")
    async def list_facts(s: Scope) -> list[FactOut]:
        docs = await s.find("facts")
        docs.sort(key=lambda d: d.get("created_at") or datetime.min.replace(tzinfo=UTC))
        return [fact_out(d) for d in docs]

    async def _fact(s: db.Scoped, fact_id: str) -> dict[str, Any]:
        oid = db.object_id(fact_id)
        doc = await s.find_one("facts", {"_id": oid}) if oid else None
        if not doc:
            raise HTTPException(404, "Fact not found")
        return doc

    class FactEdit(BaseModel):
        text: str = Field(min_length=1, max_length=300)

    @r.patch("/me/facts/{fact_id}")
    async def edit_fact(fact_id: str, body: FactEdit, s: Scope) -> FactOut:
        doc = await _fact(s, fact_id)
        sources = [x for x in doc.get("sources", []) if x["label"] != "You"] + [{"label": "You"}]
        changes = {"text": body.text.strip(), "sources": sources, "confirmed": False}
        await s.update_one("facts", {"_id": doc["_id"]}, {"$set": changes})
        return fact_out({**doc, **changes})

    class Resolve(BaseModel):
        option: int = Field(ge=0)

    @r.post("/me/facts/{fact_id}/resolve")
    async def resolve_fact(fact_id: str, body: Resolve, s: Scope) -> FactOut:
        doc = await _fact(s, fact_id)
        options = (doc.get("conflict") or {}).get("options") or []
        if body.option >= len(options):
            raise HTTPException(422, "No such option")
        chosen = options[body.option]
        changes = {"text": chosen["text"], "sources": chosen["sources"], "conflict": None}
        await s.update_one("facts", {"_id": doc["_id"]}, {"$set": changes})
        return fact_out({**doc, **changes})

    @r.delete("/me/facts/{fact_id}", status_code=204)
    async def delete_fact(fact_id: str, s: Scope) -> Response:
        doc = await _fact(s, fact_id)
        await s.delete_many("facts", {"_id": doc["_id"]})
        return Response(status_code=204)

    @r.post("/me/facts/confirm", status_code=204)
    async def confirm_facts(s: Scope, database: DB) -> Response:
        if await s.find_one("facts", {"conflict": {"$ne": None}}):
            raise HTTPException(409, "Answer the open questions first.")
        await database.facts.update_many({"user_id": s.user_id}, {"$set": {"confirmed": True}})
        return Response(status_code=204)

    # --- tables ---

    class TableIn(BaseModel):
        name: str = Field(min_length=1, max_length=120)
        goal: Goal
        search: dict[str, Any] = Field(default_factory=dict)

    class TableOut(BaseModel):
        id: str
        name: str
        goal: Goal
        search: dict[str, Any]

    def table_out(doc: dict[str, Any]) -> TableOut:
        return TableOut(id=str(doc["_id"]), name=doc["name"], goal=doc["goal"], search=doc.get("search", {}))

    @r.post("/tables", status_code=201)
    async def create_table(body: TableIn, s: Scope) -> TableOut:
        doc = {**body.model_dump(), "created_at": datetime.now(UTC)}
        doc["_id"] = await s.insert("tables", doc)
        return table_out(doc)

    @r.get("/tables")
    async def list_tables(s: Scope) -> list[TableOut]:
        return [table_out(d) for d in await s.find("tables")]

    async def _table(s: db.Scoped, table_id: str) -> dict[str, Any]:
        oid = db.object_id(table_id)
        doc = await s.find_one("tables", {"_id": oid}) if oid else None
        if not doc:
            raise HTTPException(404, "Table not found")
        return doc

    @r.get("/tables/{table_id}")
    async def get_table(table_id: str, s: Scope) -> TableOut:
        return table_out(await _table(s, table_id))

    @r.delete("/tables/{table_id}", status_code=204)
    async def delete_table(table_id: str, s: Scope) -> Response:
        doc = await _table(s, table_id)
        await s.delete_many("people", {"table_id": doc["_id"]})
        await s.delete_many("jobs", {"table_id": doc["_id"]})
        await s.delete_many("tables", {"_id": doc["_id"]})
        return Response(status_code=204)

    return r


async def _check_key(key: str) -> None:
    """Check the key with /inspect, which is free and doesn't use daily calls."""
    async with monid.MonidClient(key) as client:
        await client.inspect(*monid.LINKEDIN_SEARCH)


app = create_app()
