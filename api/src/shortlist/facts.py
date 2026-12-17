"""Facts about the user (from the CV) and about each person (from their profile)."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel

from shortlist import ai
from shortlist.untrusted import DATA_RULES, data_block

Category = Literal["work", "project", "skill"]


class Fact(BaseModel):
    id: str
    about: Literal["user", "person"]
    category: str
    text: str
    source: str


# --- user facts -----------------------------------------------------------


class _ExtractedFact(BaseModel):
    category: Category
    text: str
    quote: str


class _ExtractedFacts(BaseModel):
    facts: list[_ExtractedFact]


USER_FACTS_SYSTEM = f"""You extract facts about a job seeker from their CV.

{DATA_RULES}

Return short, specific, checkable facts: roles held, things they built or shipped,
results with numbers, notable skills. Write each fact in the third person.
For each fact, `quote` must be copied exactly, character for character, from the CV:
the shortest passage that proves the fact. Leave out anything the CV doesn't state.
Never include phone numbers, addresses, dates of birth or text shown as [removed].
Return at most 15 facts."""


async def extract_user_facts(cfg: ai.AIConfig, cv_text: str) -> list[Fact]:
    result = await ai.generate(cfg, USER_FACTS_SYSTEM, data_block("cv", cv_text), _ExtractedFacts)
    norm_cv = _norm(cv_text)
    facts: list[Fact] = []
    for item in result.value.facts:
        if not item.quote.strip() or _norm(item.quote) not in norm_cv:
            continue  # can't prove it from the CV, so drop it
        facts.append(
            Fact(
                id=f"u{len(facts) + 1}",
                about="user",
                category=item.category,
                text=item.text.strip(),
                source=f'CV: "{item.quote.strip()}"',
            )
        )
    return facts


# --- person facts ---------------------------------------------------------
# Built in code from the profile, not by the AI, so they can't be invented.
# The profile shape is not confirmed yet: adjust after running the probe.


def person_facts(profile: dict[str, Any]) -> list[Fact]:
    p = profile.get("person", profile)
    out: list[Fact] = []

    def add(category: str, text: str, source: str) -> None:
        text = " ".join(str(text).split())
        if text:
            out.append(Fact(id=f"p{len(out) + 1}", about="person", category=category, text=text, source=source))

    name = p.get("name") or "This person"
    if p.get("title") and p.get("company"):
        add("work", f"{name} is {p['title']} at {p['company']}", "LinkedIn profile: title and company")
    if p.get("headline"):
        add("work", f"Headline: {p['headline']}", "LinkedIn profile: headline")
    if p.get("location"):
        add("work", f"Based in {p['location']}", "LinkedIn profile: location")
    for sentence in _sentences(p.get("bio") or p.get("summary") or ""):
        add("work", f"Bio: {sentence}", "LinkedIn profile: bio")
    for item in (p.get("experience") or [])[:6]:
        add("work", f"Experience: {_describe(item)}", "LinkedIn profile: experience")
    for item in (p.get("education") or [])[:3]:
        add("work", f"Education: {_describe(item)}", "LinkedIn profile: education")
    skills = [s if isinstance(s, str) else _describe(s) for s in (p.get("skills") or [])[:15]]
    if skills:
        add("skill", "Skills listed: " + ", ".join(skills), "LinkedIn profile: skills")
    return out


def _describe(item: Any) -> str:
    if isinstance(item, dict):
        parts = [f"{k}: {v}" for k, v in item.items() if v not in (None, "", [], {}) and not str(k).lower().endswith("url")]
        return "; ".join(parts)
    return str(item)


def _sentences(text: str) -> list[str]:
    text = " ".join(str(text).split())
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if len(s) > 3][:8]


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()


def facts_block(facts: list[Fact]) -> str:
    return json.dumps([f.model_dump(include={"id", "category", "text"}) for f in facts], ensure_ascii=False, indent=1)
