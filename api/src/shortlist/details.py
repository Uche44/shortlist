"""Screen 2, "Add your details": turn a CV, LinkedIn profile, links and sample
messages into facts about the user, each with its sources.

Every fact is grounded: CV and web-page facts must quote their source word for
word, LinkedIn facts are built in code from the profile, and merging can only
pick among existing facts, never write new text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlparse

from bson import ObjectId
from pydantic import BaseModel
from pymongo.asynchronous.database import AsyncDatabase

from shortlist import ai, cv, monid, monid_service, usage
from shortlist.untrusted import DATA_RULES, data_block

Category = Literal["work", "project", "skill"]
MAX_LINKS = 5
MAX_PAGE_CHARS = 20_000
MAX_CV_CHARS = 30_000


class AICapReached(Exception):
    pass


@dataclass
class Candidate:
    category: str
    text: str
    sources: list[dict[str, str]]


@dataclass
class ReadResult:
    added: int = 0
    conflicts: int = 0
    notes: list[str] = field(default_factory=list)


async def generate(db: AsyncDatabase, user_id: ObjectId, role: str, system: str, user: str, schema):
    """Every AI call made for a user goes through the daily cap."""
    if not await usage.reserve(db, user_id, usage.AI, usage.ai_daily_cap()):
        raise AICapReached()
    return await ai.generate(ai.config_from_env(role), system, user, schema)


# --- quoted facts from text (CV, web pages) ---------------------------------


class _Quoted(BaseModel):
    category: Category
    text: str
    quote: str


class _QuotedList(BaseModel):
    facts: list[_Quoted]


def _quoted_system(what: str) -> str:
    return f"""You extract facts about a person from their {what}.

{DATA_RULES}

Return short, specific, checkable facts in the third person: roles held, things they
built or shipped, results with numbers, notable skills. Combine all skills into one
fact. For each fact, `quote` must be copied exactly, character for character, from the
text: the shortest passage that proves the fact. Leave out anything the text doesn't
state. Never include phone numbers, addresses, dates of birth, or text shown as [removed].
Return at most 15 facts."""


async def quoted_facts(db: AsyncDatabase, user_id: ObjectId, text: str, what: str, label: str) -> list[Candidate]:
    result = await generate(db, user_id, "fast", _quoted_system(what), data_block(what, text), _QuotedList)
    norm = _norm(text)
    out = []
    for item in result.value.facts:
        quote = item.quote.strip()
        if quote and _norm(quote) in norm and item.text.strip():
            out.append(Candidate(item.category, item.text.strip(), [{"label": label, "quote": quote}]))
    return out


# --- LinkedIn ---------------------------------------------------------------


def linkedin_facts(profile: dict[str, Any]) -> list[Candidate]:
    src = [{"label": "LinkedIn"}]
    out: list[Candidate] = []
    for job in (profile.get("experience") or [])[:6]:
        if not isinstance(job, dict) or not job.get("title"):
            continue
        text = job["title"] + (f" at {job['company']}" if job.get("company") else "")
        start, end = _year(job.get("startDate")), _year(job.get("endDate"))
        if start:
            text += f", {start} to {end or 'now'}" if end != start else f", {start}"
        out.append(Candidate("work", text, list(src)))
    for school in (profile.get("education") or [])[:3]:
        if isinstance(school, dict) and school.get("school"):
            text = ", ".join(x for x in (school.get("degree"), school.get("school")) if x)
            out.append(Candidate("work", f"Studied {text}", list(src)))
    skills = [s for s in (profile.get("skills") or []) if isinstance(s, str)][:12]
    if skills:
        out.append(Candidate("skill", ", ".join(skills), list(src)))
    return out


def _year(value: Any) -> str | None:
    match = re.match(r"(\d{4})", str(value or ""))
    return match.group(1) if match else None


def normalize_linkedin_url(url: str) -> str | None:
    url = url.strip()
    if not url:
        return None
    if not url.startswith("http"):
        url = "https://" + url
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return None
    if not parsed.path.startswith("/in/"):
        return None
    return f"https://www.linkedin.com{parsed.path.rstrip('/')}"


def normalize_link(url: str) -> str | None:
    url = url.strip()
    if not url:
        return None
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or "." not in parsed.hostname:
        return None
    return url


def link_label(url: str) -> str:
    host = (urlparse(url).hostname or url).removeprefix("www.")
    return "GitHub" if host == "github.com" else host


# --- writing style ----------------------------------------------------------


class _Style(BaseModel):
    description: str


STYLE_SYSTEM = f"""You describe how someone writes, from messages they wrote.

{DATA_RULES}

In one or two short sentences, describe their tone, sentence length and how they open
and close. Describe style only: never repeat names, facts or anything the messages say."""


# --- merging ----------------------------------------------------------------


class _Group(BaseModel):
    fact_ids: list[int]
    keep_id: int


class _Conflict(BaseModel):
    question: str
    fact_ids: list[int]


class _Merge(BaseModel):
    duplicates: list[_Group]
    conflicts: list[_Conflict]


MERGE_SYSTEM = f"""You tidy a list of facts about one person that came from different sources.

{DATA_RULES}

- duplicates: groups of facts that say the same thing. `keep_id` is the clearest one.
- conflicts: facts that can't both be true, such as different start dates for the same
  job. `question` asks the person which is right, in under 12 words, e.g.
  "When did you start at Mosaic Pay?"
Only use the given ids. Leave out facts that are fine on their own."""


def apply_merge(cands: list[Candidate], merge: _Merge) -> list[dict[str, Any]]:
    """Build final facts. Text always comes from an existing candidate."""
    used: set[int] = set()
    facts: list[dict[str, Any]] = []
    valid = range(len(cands))

    for conflict in merge.conflicts:
        ids = [i for i in dict.fromkeys(conflict.fact_ids) if i in valid and i not in used]
        if len(ids) < 2:
            continue
        used.update(ids)
        options = [{"text": cands[i].text, "sources": cands[i].sources} for i in ids]
        facts.append({
            "category": cands[ids[0]].category,
            "text": cands[ids[0]].text,
            "sources": cands[ids[0]].sources,
            "conflict": {"question": conflict.question.strip()[:120], "options": options},
        })

    for group in merge.duplicates:
        ids = [i for i in dict.fromkeys(group.fact_ids) if i in valid and i not in used]
        if not ids:
            continue
        keep = group.keep_id if group.keep_id in ids else ids[0]
        used.update(ids)
        sources = _union(s for i in ids for s in cands[i].sources)
        facts.append({"category": cands[keep].category, "text": cands[keep].text, "sources": sources, "conflict": None})

    for i in valid:
        if i not in used:
            facts.append({"category": cands[i].category, "text": cands[i].text, "sources": cands[i].sources, "conflict": None})
    return facts


def _union(sources) -> list[dict[str, str]]:
    seen, out = set(), []
    for s in sources:
        if s["label"] not in seen:
            seen.add(s["label"])
            out.append(s)
    return out


# --- the whole read ---------------------------------------------------------


async def read_details(
    db: AsyncDatabase,
    user_id: ObjectId,
    *,
    cv_name: str | None = None,
    cv_bytes: bytes | None = None,
    linkedin_url: str | None = None,
    links: list[str] | None = None,
    samples: list[str] | None = None,
) -> ReadResult:
    result = ReadResult()
    cands: list[Candidate] = []

    if cv_bytes:
        # Read in memory only: the upload is never written to disk, so nothing is left to delete.
        text = cv.redact(cv.read_bytes(cv_name or "cv.pdf", cv_bytes))[:MAX_CV_CHARS]
        if text.strip():
            cands += await quoted_facts(db, user_id, text, "CV", "CV")
        else:
            result.notes.append("We couldn't read any text in the CV. Is it a scanned image?")

    if linkedin_url:
        run = await monid_service.run_counted(db, user_id, monid.LINKEDIN_ENRICH, {"url": linkedin_url})
        if run.outcome is monid.Outcome.OK and isinstance(run.output, dict):
            cands += linkedin_facts(run.output)
        elif run.outcome is monid.Outcome.NOT_FOUND:
            result.notes.append("LinkedIn: no public profile at that link.")
        elif run.outcome is monid.Outcome.RATE_LIMITED:
            result.notes.append("LinkedIn: today's free profile calls are used up. Try again tomorrow.")
        else:
            result.notes.append("LinkedIn: the profile couldn't be read. Try again.")

    if links:
        # Rule 9: pages are fetched by Monid, never by our server.
        run = await monid_service.run_counted(db, user_id, monid.FETCH_PAGE, {"urls": links[:MAX_LINKS], "format": "markdown"})
        pages = (run.output or {}).get("results", []) if run.outcome is monid.Outcome.OK else []
        read_urls = set()
        for page in pages:
            text = str(page.get("text") or "")[:MAX_PAGE_CHARS]
            url = page.get("url") or page.get("final_url") or ""
            title = str(page.get("title") or "").lower()
            if len(text.strip()) < 40 or "robot or human" in title or "/blocked" in str(page.get("final_url") or ""):
                continue  # empty, or a bot-check page instead of the real one
            read_urls.add(url)
            cands += await quoted_facts(db, user_id, text, "web page", link_label(url))
        for url in links[:MAX_LINKS]:
            if url not in read_urls:
                result.notes.append(f"{link_label(url)}: the page couldn't be read.")

    if samples:
        joined = "\n\n".join(data_block(f"message-{i}", s) for i, s in enumerate(samples, 1))
        style = await generate(db, user_id, "fast", STYLE_SYSTEM, joined, _Style)
        await db.users.update_one(
            {"_id": user_id},
            {"$set": {"writing_style": style.value.description.strip()[:600], "writing_samples": samples}},
        )

    if not cands:
        return result

    if len({s["label"] for c in cands for s in c.sources}) > 1:
        listing = "\n".join(f"{i}. [{c.category}] {c.text} (from {', '.join(s['label'] for s in c.sources)})" for i, c in enumerate(cands))
        merge = (await generate(db, user_id, "fast", MERGE_SYSTEM, data_block("facts", listing), _Merge)).value
    else:
        merge = _Merge(duplicates=[], conflicts=[])
    facts = apply_merge(cands, merge)

    existing = {_norm(f["text"]) for f in await db.facts.find({"user_id": user_id}, {"text": 1}).to_list()}
    now = datetime.now(UTC)
    new_docs = [
        {**f, "user_id": user_id, "confirmed": False, "created_at": now}
        for f in facts
        if _norm(f["text"]) not in existing or f["conflict"]
    ]
    if new_docs:
        await db.facts.insert_many(new_docs)
    result.added = len(new_docs)
    result.conflicts = sum(1 for f in new_docs if f["conflict"])
    return result


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()
