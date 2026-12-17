"""Write an email from stored facts, then check it in code before anyone sees it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel

from shortlist import ai
from shortlist.facts import Fact, facts_block
from shortlist.untrusted import DATA_RULES, data_block

MAX_WORDS = 120


class Claim(BaseModel):
    text: str
    fact_id: str


class Draft(BaseModel):
    subject: str
    body: str
    claims: list[Claim]
    connection_found: bool
    connection_note: str


@dataclass
class Brief:
    goal: str
    goal_details: str
    user_facts: list[Fact]
    person_name: str
    person_facts: list[Fact]
    writing_samples: list[str] = field(default_factory=list)
    never_mention: list[str] = field(default_factory=list)


@dataclass
class Written:
    draft: Draft | None
    problems: list[str]
    model_served: str | None
    attempts: int


GOALS = {
    "job": "The user is looking for a job and wants a conversation with this person about it.",
    "sell": "The user wants to offer this person something they sell.",
    "meet": "The user wants to meet this person.",
}

SYSTEM = f"""You write short, personal first emails from a user to one person.

{DATA_RULES}

Rules:
- Every factual statement about the user or the person must come from the listed facts.
  Don't add anything else: no guesses about their team, interests, plans or feelings.
- Use one or two facts about the user, not the whole CV.
- Never say or imply the person or their company is hiring. You don't know that. If it
  matters, ask a question instead.
- Under {MAX_WORDS} words in the body. Plain text. No greeting placeholders.
- Find a real connection between a user fact and a person fact if there is one. If there
  isn't, set connection_found to false, say why in connection_note, and write a plain,
  honest email without pretending there is one.
- Match the tone of the user's writing samples. Copy their tone only, never their content.
- Never mention anything on the never-mention list.

`claims` lists every factual phrase you used: `text` is copied exactly from the body,
and `fact_id` is the ID of the fact it comes from."""


def _prompt(b: Brief, feedback: list[str] | None) -> str:
    parts = [
        f"Goal: {GOALS.get(b.goal, b.goal)}",
        data_block("goal-details (written by the user)", b.goal_details),
        "Facts about the user:",
        data_block("user-facts", facts_block(b.user_facts)),
        f"Facts about {b.person_name}:",
        data_block("linkedin-profile-facts", facts_block(b.person_facts)),
    ]
    for i, sample in enumerate(b.writing_samples, 1):
        parts.append(data_block(f"writing-sample-{i}", sample))
    if b.never_mention:
        parts.append("Never mention: " + "; ".join(b.never_mention))
    if feedback:
        parts.append("Your last draft failed these checks. Fix all of them:\n- " + "\n- ".join(feedback))
    return "\n\n".join(parts)


async def write(cfg: ai.AIConfig, brief: Brief) -> Written:
    """Write, check, retry once with the problems, then give up. Never returns an unchecked draft."""
    feedback: list[str] | None = None
    served: str | None = None
    for attempt in (1, 2):
        try:
            result = await ai.generate(cfg, SYSTEM, _prompt(brief, feedback), Draft)
        except ai.AIError as exc:
            feedback = [str(exc)]
            continue
        served = result.model_served
        problems = check(result.value, brief)
        if not problems:
            return Written(result.value, [], served, attempt)
        feedback = problems
    return Written(None, feedback or ["unknown error"], served, 2)


# --- checks ---------------------------------------------------------------

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_WORD = re.compile(r"\b[\w'’-]+\b")


def check(draft: Draft, brief: Brief) -> list[str]:
    problems: list[str] = []
    facts = {f.id: f for f in brief.user_facts + brief.person_facts}
    body = draft.body
    norm_body = _norm(body)

    for claim in draft.claims:
        if claim.fact_id not in facts:
            problems.append(f"Claim {claim.text!r} cites fact {claim.fact_id!r}, which doesn't exist.")
        if not claim.text.strip() or _norm(claim.text) not in norm_body:
            problems.append(f"Claim {claim.text!r} doesn't appear word for word in the body.")

    cited = {c.fact_id for c in draft.claims if c.fact_id in facts}
    user_cited = [i for i in cited if facts[i].about == "user"]
    person_cited = [i for i in cited if facts[i].about == "person"]
    if not 1 <= len(user_cited) <= 2:
        problems.append(f"Use one or two facts about the user; this uses {len(user_cited)}.")
    if not person_cited:
        problems.append("Use at least one fact about the person.")

    all_fact_text = " ".join(f.text for f in facts.values())
    fact_numbers = {_digits(n) for n in _NUMBER.findall(all_fact_text)}
    for number in _NUMBER.findall(body + " " + draft.subject):
        if _digits(number) not in fact_numbers:
            problems.append(f"The number {number} isn't in any fact.")

    words = len(_WORD.findall(body))
    if words >= MAX_WORDS:
        problems.append(f"The body is {words} words; keep it under {MAX_WORDS}.")

    for sentence in re.split(r"(?<=[.!?])\s+", body):
        if re.search(r"\bhiring\b|\bopen (role|position)s?\b|\bvacanc", sentence, re.I) and not sentence.strip().endswith("?"):
            problems.append(f"Don't state that they're hiring; ask instead: {sentence.strip()!r}")

    for term in brief.never_mention:
        if term.strip() and term.strip().lower() in (body + " " + draft.subject).lower():
            problems.append(f"The email mentions {term!r}, which is on the never-mention list.")
    return problems


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    return " ".join(text.split()).lower()


def _digits(number: str) -> str:
    return re.sub(r"[.,]", "", number)
