"""Milestone 1, step 0: look at Monid's real responses before relying on them.

Runs /inspect on every allowed endpoint, then one real call to each, and saves
the raw responses under private/monid-probe/ (real people's data: never commit).
Prints only the *shape* of each response (keys and types), not the values.

Uses 4 daily calls: one each on search-by-description, linkedin/search,
linkedin/enrich and people/enrich, plus one page fetch.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from shortlist import config, monid

OUT = Path("private/monid-probe")


def shape(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "..."
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(value[0], depth + 1), f"... {len(value)} items"] if value else []
    return type(value).__name__


def save(name: str, data: Any) -> None:
    (OUT / f"{name}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--description", required=True, help="who to search for, e.g. 'engineering managers at fintechs in Lagos'")
    parser.add_argument("--title", default="Engineering Manager")
    parser.add_argument("--location", default="Lagos")
    parser.add_argument("--yes", action="store_true", help="don't ask before spending daily calls")
    args = parser.parse_args()

    print("This uses 1 call on each of: search-by-description, linkedin/search, linkedin/enrich, people/enrich (30/day each), plus 1 page fetch.")
    if not args.yes and input("Go ahead? [y/N] ").strip().lower() != "y":
        return

    OUT.mkdir(parents=True, exist_ok=True)
    save("_when", {"probed_at": datetime.now(UTC).isoformat()})
    async with monid.MonidClient(config.require_env("MONID_API_KEY")) as client:
        for provider, endpoint in sorted(monid.ALLOWED):
            info = await client.inspect(provider, endpoint)
            save("inspect" + endpoint.replace("/", "_"), info)
            print(f"\n/inspect {provider} {endpoint}\n  price: {info.get('price')!r}")
            print("  limits:", (info.get("offer") or {}).get("limits"))
            print("  input:", json.dumps((info.get("input") or {}).get("body", {}).get("properties", {}))[:400])

        calls: list[tuple[str, tuple[str, str], dict[str, Any]]] = [
            ("search-by-description", monid.SEARCH_BY_DESCRIPTION, {"description": args.description, "limit": 2}),
            ("linkedin-search", monid.LINKEDIN_SEARCH, {"title": args.title, "location": args.location, "limit": 2}),
            ("fetch", monid.FETCH_PAGE, {"urls": ["https://example.com"], "format": "markdown"}),
        ]
        linkedin_url = None
        for name, (provider, endpoint), body in calls:
            try:
                result = await client.run(provider, endpoint, body)
            except monid.MonidError as exc:
                print(f"\n{name}: error: {exc}")
                continue
            save("run_" + name, result.raw or {"outcome": result.outcome})
            print(f"\n{name}: {result.outcome} (provider HTTP {result.provider_status})")
            print("  shape:", json.dumps(shape(result.raw))[:1500])
            if name == "linkedin-search" and isinstance(result.output, dict):
                people = result.output.get("people") or []
                linkedin_url = next((p.get("linkedinUrl") for p in people if p.get("linkedinUrl")), None)

        if not linkedin_url:
            print("\nNo LinkedIn URL in the search result, so skipping the enrich calls. Check run_linkedin-search.json.")
            return
        for name, endpoint in (("linkedin-enrich", monid.LINKEDIN_ENRICH), ("work-email", monid.WORK_EMAIL)):
            try:
                result = await client.run(*endpoint, {"url": linkedin_url})
            except monid.MonidError as exc:
                print(f"\n{name}: error: {exc}")
                continue
            save("run_" + name, result.raw or {"outcome": result.outcome})
            print(f"\n{name}: {result.outcome} (provider HTTP {result.provider_status})")
            print("  shape:", json.dumps(shape(result.raw))[:1500])

    print(f"\nRaw responses saved in {OUT}/ (contains real people's data; it's git-ignored).")


if __name__ == "__main__":
    asyncio.run(main())
