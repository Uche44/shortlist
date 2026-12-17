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
    # True when the last attempt failed in the AI call itself, not in our checks.
    # Those messages name the provider, so they must stay out of the blind file.
    ai_error: bool = False


GOALS = {
    "job": "The user is looking for a job and wants a conversation with this person about it.",
    "sell": "The user wants to offer this person something they sell.",
    "meet": "The user wants to meet this person.",
}

SYSTEM = f"""You write short, personal first emails from a user to one person.

{DATA_RULES}

Voice and shape:
- The user is the sender. Write in the first person as the user ("I", "my"), and speak to
  the person directly as "you". Never describe the person in the third person, and never
  use their name after the greeting.
- Start with a greeting line using their first name, e.g. "Hi Paul,".
- The first sentence after the greeting says who the user is, in the user's voice
  (e.g. "I'm a fullstack engineer who co-founded Flow, ..."). Then make the link to the
  person, then the ask.
- Facts are notes, not sentences to paste. Rephrase them into correct, natural English:
  fix tense, person and capitals ("Co-own Flow" becomes "co-founded Flow" or "co-own
  Flow"; "Based in Lagos" becomes "based in Lagos"). Keep the meaning; don't add to it.
- Leave out the sign-off and the user's name. The app adds them. No placeholders such as
  "[Your Name]".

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

`claims` covers every statement in the body about the user or the person, with no
exceptions. If you can't point to a fact for a statement, leave the statement out.
- `text` is a short span (3 to 10 words) copied character for character from your body.
  Don't add or change a word: if the body says "who built Flow", the span is
  "built Flow", not "I built Flow".
- `fact_id` is the ID of the fact behind that span.
- Use facts about the user from one or two fact IDs, and at least one fact about the person."""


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
    feedback: list[str] | None = None  # check failures, shown to the model on retry
    served: str | None = None
    last_problems: list[str] = ["unknown error"]
    ai_error = False
    for attempt in (1, 2):
        try:
            result = await ai.generate(cfg, SYSTEM, _prompt(brief, feedback), Draft)
        except ai.AIError as exc:
            last_problems, ai_error = [str(exc)], True
            continue
        served = result.model_served
        problems = check(result.value, brief)
        if not problems:
            return Written(result.value, [], served, attempt)
        feedback = last_problems = problems
        ai_error = False
    return Written(None, last_problems, served, 2, ai_error)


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

    problems += _voice_problems(body, brief.person_name)
    problems += _opening_problems(draft, body, facts)

    for term in brief.never_mention:
        if term.strip() and term.strip().lower() in (body + " " + draft.subject).lower():
            problems.append(f"The email mentions {term!r}, which is on the never-mention list.")
    return problems


_GREETING = re.compile(r"^\s*(?:hi|hello|hey|dear|good (?:morning|afternoon|evening))\b[^,\n]{0,60}[,!]?\s*", re.I)
_FIRST_PERSON = re.compile(r"\b(?:I|I['’](?:m|ve|d|ll)|my|me)\b")
_PLACEHOLDER = re.compile(r"\[[^\]]{1,40}\]|\{[^}]{1,40}\}|<[^>]{1,40}>")
_NAME_SKIP = {"mba", "phd", "msc", "bsc", "cpa", "pmp", "jr", "sr", "dr", "mr", "mrs", "ms"}


def _voice_problems(body: str, person_name: str) -> list[str]:
    """The email must be from the user, in their voice, to the person, not about them."""
    problems: list[str] = []
    for match in _PLACEHOLDER.findall(body):
        problems.append(f"Remove the placeholder {match}; leave out the sign-off and name.")

    _, first = _first_sentence(body)
    rest = _GREETING.sub("", body, count=1).strip()
    if not _FIRST_PERSON.search(first):
        problems.append(
            f"The first sentence after the greeting must introduce the user in the first person (I'm …): {first!r}"
        )

    for token in re.findall(r"[^\W\d_]+", person_name):
        if len(token) < 3 or token.lower() in _NAME_SKIP:
            continue
        # Case-sensitive, and "Will you…" / "Hope you're…" at a sentence start isn't a name.
        forms = {token, token.title()}
        pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, forms)) + r")\b")
        if any(not _word_before_you(rest, m) for m in pattern.finditer(rest)):
            problems.append(f"Don't use {token!r} after the greeting; speak to them as \"you\".")
            break
    return problems


def _first_sentence(body: str) -> tuple[str, str]:
    """(greeting, first sentence after it)."""
    match = _GREETING.match(body)
    greeting = match.group(0).strip() if match else ""
    rest = body[match.end():].strip() if match else body.strip()
    return greeting, (re.split(r"(?<=[.!?])\s+", rest, maxsplit=1)[0] if rest else "")


def _opening_problems(draft: Draft, body: str, facts: dict[str, Fact]) -> list[str]:
    """Open with a greeting, then say who the user is before anything about the person."""
    greeting, first = _first_sentence(body)
    problems: list[str] = []
    if not greeting:
        problems.append('Start the body with a greeting line using their first name, e.g. "Hi Paul,".')
    norm_first = _norm(first)
    user_claims = [c for c in draft.claims if c.fact_id in facts and facts[c.fact_id].about == "user"]
    if first and not any(_norm(c.text) in norm_first or norm_first in _norm(c.text) for c in user_claims):
        problems.append(
            f"The first sentence after the greeting must say who the user is, using a fact about the user: {first!r}"
        )
    return problems


def _word_before_you(text: str, m: re.Match[str]) -> bool:
    before = text[: m.start()].rstrip()
    at_start = not before or before[-1] in ".!?"
    return at_start and re.match(r"\s+you(?:r|['’]\w+)?\b", text[m.end():], re.I) is not None


_DASHES = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2212"})


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("“", '"').replace("”", '"').translate(_DASHES)
    return " ".join(text.split()).lower()


def _digits(number: str) -> str:
    return re.sub(r"[.,]", "", number)
