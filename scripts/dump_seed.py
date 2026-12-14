"""Write a hand-written seed genome as JSON so it can be emitted or diffed by path.

``topoforge emit`` takes a genome file, but the Track B seeds (``seed:search`` and friends) only
exist as Python factories. This dumps one to disk, which is what ``make docker-check-b`` needs
to build the image that carries the bundled runbook corpus.

    python scripts/dump_seed.py --track b --seed seed:search --out build/track_b/seed_search.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from topoforge.seeds import seed_by_name


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--track", default="a", help="benchmark track id (a | b)")
    parser.add_argument(
        "--seed", required=True, help="seed name, e.g. seed:verified or seed:search"
    )
    parser.add_argument("--out", required=True, help="path of the JSON file to write")
    args = parser.parse_args(argv[1:])

    try:
        genome = seed_by_name(args.track, args.seed)
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(genome.model_dump(mode="json"), indent=2, ensure_ascii=False, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {out} ({genome.genome_id or genome.content_hash()})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
