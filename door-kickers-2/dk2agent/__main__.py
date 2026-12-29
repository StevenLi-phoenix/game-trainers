"""Command-line interface for scoring recorded episode evidence."""

from argparse import ArgumentParser
from dataclasses import asdict
import json
from pathlib import Path

from dk2agent.metrics import DamageEvidence, EpisodeOutcome, EpisodeResult, TimeSource, summarize


def read_results(path: Path) -> list[EpisodeResult]:
    results = []
    with path.open(encoding="utf-8-sig") as source:
        for number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                entry["outcome"] = EpisodeOutcome(entry.get("outcome", "unknown"))
                entry["damage"] = DamageEvidence(entry.get("damage", "unknown"))
                if entry.get("time_source") is not None:
                    entry["time_source"] = TimeSource(entry["time_source"])
                if "evidence" in entry:
                    if type(entry["evidence"]) is not list:
                        raise ValueError("evidence must be an array")
                    entry["evidence"] = tuple(entry["evidence"])
                results.append(EpisodeResult(**entry))
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise ValueError(f"{path}:{number}: {error}") from error
    return results


def main() -> None:
    parser = ArgumentParser(description="DK2-Agent episode evidence tools")
    parser.add_argument("evidence", type=Path, help="one episode evidence record per line (JSONL)")
    args = parser.parse_args()
    try:
        summary = summarize(read_results(args.evidence))
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    result = asdict(summary)
    result.update(success_rate=summary.success_rate, gate_passed=summary.gate_passed)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
