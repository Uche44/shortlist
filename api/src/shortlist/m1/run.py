"""Milestone 1: write emails to 5 real people with two models, for a blind comparison.

Reads private/m1/input.json (see api/examples/m1-input.example.json), then:
  1. reads the CV, strips private details, extracts facts with the default model
  2. finds people with Monid and gets each profile (fetched once, saved for reuse)
  3. writes one email per person with each model, from exactly the same input
  4. saves private/compare/<run-id>/emails.md (labels A/B, no model names)
     and private/compare/<run-id>/key.json (which is which; not printed)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from shortlist import ai, config, cv, monid
from shortlist.emails import Brief, Written, write
from shortlist.facts import Fact, extract_user_facts, person_facts

PRIVATE = Path("private")


class Input(BaseModel):
    cv: str
    writing_samples: list[str]
    goal: str = "job"
    goal_details: str
    search_description: str
    your_name: str = ""  # used only for the sign-off, added by us, not by the model
    never_mention: list[str] = []
    people: int = 5


# --- people from Monid (shapes to confirm with the probe) --------------------


def people_from_search(output: Any) -> list[dict[str, Any]]:
    people = (output or {}).get("people") or []
    return [p for p in people if isinstance(p, dict) and p.get("linkedinUrl")]


async def find_people(inp: Input) -> list[dict[str, Any]]:
    async with monid.MonidClient(config.require_env("MONID_API_KEY")) as client:
        print(f"Searching Monid for: {inp.search_description!r} (this can take about a minute)")
        found = await client.run(*monid.SEARCH_BY_DESCRIPTION, {"description": inp.search_description, "limit": inp.people})
        if found.outcome is not monid.Outcome.OK:
            raise SystemExit(f"Search didn't work: {found.outcome} (provider HTTP {found.provider_status})")
        people = people_from_search(found.output)[: inp.people]
        if not people:
            raise SystemExit("The search found nobody with a LinkedIn URL. Try a different description.")
        for i, person in enumerate(people, 1):
            print(f"Getting profile {i}/{len(people)}")
            result = await client.run(*monid.LINKEDIN_ENRICH, {"url": person["linkedinUrl"]})
            person["_profile_outcome"] = str(result.outcome)
            person["_profile"] = result.output if result.outcome is monid.Outcome.OK else None
            if result.outcome is monid.Outcome.RATE_LIMITED:
                print("Daily limit reached; the rest are left without a profile.")
                break
        return people


# --- output ---------------------------------------------------------------


def render_email(label: str, w: Written, facts: dict[str, Fact], your_name: str = "") -> list[str]:
    lines = [f"### Email {label}", ""]
    if w.draft is None and w.ai_error:
        return lines + ["**Couldn't be written: the AI call failed.** The error is in key.json.", ""]
    if w.draft is None:
        lines += ["**Didn't pass the checks after a retry.** Problems:", ""]
        lines += [f"- {p}" for p in w.problems] + [""]
        return lines
    d = w.draft
    if not d.connection_found:
        lines += [f"> **No real connection found.** {d.connection_note}", ""]
    sign_off = "Thanks,  \n" + your_name if your_name else "Thanks,"
    lines += [f"**Subject:** {d.subject}", "", d.body, "", sign_off, "", "**Sources**", ""]
    for c in d.claims:
        f = facts[c.fact_id]
        who = "about you" if f.about == "user" else "about them"
        lines.append(f'- "{c.text}" — {who} [{f.id}]: {f.text} ({f.source})')
    return lines + [""]


def describe(person: dict[str, Any]) -> str:
    bits = [person.get("title"), person.get("company"), person.get("location")]
    return ", ".join(str(b) for b in bits if b)


# --- main -----------------------------------------------------------------


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", default=str(PRIVATE / "m1" / "input.json"))
    parser.add_argument("--reuse", metavar="RUN_ID", help="reuse the people fetched in an earlier run (no Monid calls)")
    parser.add_argument("--yes", action="store_true", help="don't ask before spending daily calls")
    args = parser.parse_args()

    input_path = Path(args.input)
    inp = Input.model_validate_json(input_path.read_text(encoding="utf-8"))
    base = input_path.parent

    # Fail early on missing keys, before spending anything.
    fast = ai.config_from_env("fast")
    writers = {"default": ai.config_from_env("writer"), "claude": ai.compare_claude_config()}
    if not args.reuse:
        config.require_env("MONID_API_KEY")

    n = inp.people
    print("Cost of this run:")
    if args.reuse:
        print(f"  Monid: 0 daily calls (reusing run {args.reuse})")
    else:
        print(f"  Monid: 1 search-by-description call + up to {n} linkedin/enrich calls (each endpoint allows 30 a day)")
    print(f"  AI: 1 facts call ({fast.provider} {fast.model})")
    for cfg in writers.values():
        print(f"      {n} to {2 * n} email calls ({cfg.provider} {cfg.model})")
    if not args.yes and input("Go ahead? [y/N] ").strip().lower() != "y":
        return

    run_id = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out = PRIVATE / "compare" / run_id
    out.mkdir(parents=True, exist_ok=True)

    # 1. facts about the user
    cv_text = cv.redact(cv.read_text(base / inp.cv))
    user_facts = await extract_user_facts(fast, cv_text)
    if not user_facts:
        raise SystemExit("No facts could be taken from the CV.")
    print(f"Found {len(user_facts)} facts about you.")
    samples = [(base / s).read_text(encoding="utf-8") for s in inp.writing_samples]

    # 2. people
    people_file = out / "people.json"
    if args.reuse:
        source = PRIVATE / "compare" / args.reuse / "people.json"
        people = json.loads(source.read_text(encoding="utf-8"))
    else:
        people = await find_people(inp)
    people_file.write_text(json.dumps(people, indent=2, ensure_ascii=False), encoding="utf-8")

    # 3. write with both models, same input
    rng = random.Random(secrets.randbits(64))
    md = [
        f"# Blind comparison — run {run_id}",
        "",
        "For each person, Email A and Email B were written from the same facts by two different models.",
        "Which model is A changes from person to person. The answers are in key.json; read it last.",
        "",
        "## Facts about you used for every email",
        "",
    ]
    md += [f"- [{f.id}] {f.text} ({f.source})" for f in user_facts] + [""]
    key: dict[str, Any] = {"run_id": run_id, "people": []}

    for i, person in enumerate(people, 1):
        name = person.get("name") or f"Person {i}"
        md += [f"## {i}. {name}", "", f"{describe(person)}  ", person.get("linkedinUrl", ""), ""]
        profile = person.get("_profile")
        if not profile:
            md += [f"_No profile ({person.get('_profile_outcome', 'missing')}), so no emails were written._", ""]
            key["people"].append({"person": i, "name": name, "skipped": True})
            continue
        p_facts = person_facts(profile)
        brief = Brief(inp.goal, inp.goal_details, user_facts, name, p_facts, samples, inp.never_mention)
        print(f"Writing emails for person {i}/{len(people)}")
        results = dict(zip(writers, await asyncio.gather(*(write(cfg, brief) for cfg in writers.values()))))

        order = list(writers)
        rng.shuffle(order)
        facts_by_id = {f.id: f for f in user_facts + p_facts}
        entry: dict[str, Any] = {"person": i, "name": name}
        for label, which in zip("AB", order):
            md += render_email(label, results[which], facts_by_id, inp.your_name)
            cfg = writers[which]
            entry[label] = {
                "provider": cfg.provider,
                "model_requested": cfg.model,
                "model_served": results[which].model_served,
                "passed_checks": results[which].draft is not None,
                "attempts": results[which].attempts,
                "problems": results[which].problems,
            }
        key["people"].append(entry)

    (out / "emails.md").write_text("\n".join(md), encoding="utf-8")
    (out / "key.json").write_text(json.dumps(key, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDone. Read {out / 'emails.md'} first, and {out / 'key.json'} only after you've picked.")
    print(f"To rewrite without new Monid calls: --reuse {run_id}")


if __name__ == "__main__":
    asyncio.run(main())
