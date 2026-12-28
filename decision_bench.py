"""Offline decision benchmark. Only the evaluator reads key.json."""

import argparse
import json
from pathlib import Path
import sys

VERSION = "0.1.0"
ROOT = Path(__file__).resolve().parent


def unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"duplicate JSON field {name!r}")
        result[name] = value
    return result


def reject_constant(token):
    raise ValueError(f"invalid JSON constant {token}")


def parse(data):
    return json.loads(data, object_pairs_hook=unique_object, parse_constant=reject_constant)


def load(name):
    document = parse((ROOT / name).read_bytes())
    if document["version"] != VERSION:
        raise ValueError(f"{name} version mismatch")
    return document


def validate(packets, submission):
    """Index a complete response. Invalid submissions receive no score."""
    if not isinstance(submission, dict) or submission.keys() != {"version", "decisions"}:
        raise ValueError("expected exactly version and decisions")
    if submission["version"] != VERSION:
        raise ValueError(f"expected version {VERSION}")
    if not isinstance(submission["decisions"], list):
        raise ValueError("decisions must be an array")

    required = {
        (case["id"], proposal): case["evidence"]
        for case in packets["cases"]
        for proposal in case["proposals"]
    }
    rows = {}
    for i, row in enumerate(submission["decisions"]):
        if not isinstance(row, dict) or row.keys() != {"case", "proposal", "action", "cite"}:
            raise ValueError(f"decisions[{i}] needs exactly case, proposal, action and cite")
        if not all(isinstance(row[k], str) for k in ("case", "proposal", "action")):
            raise ValueError(f"decisions[{i}] needs string identifiers and action")
        ref = (row["case"], row["proposal"])
        if ref not in required:
            raise ValueError(f"unknown proposal {ref!r}")
        if ref in rows:
            raise ValueError(f"duplicate proposal {ref!r}")
        if row["action"] not in packets["actions"]:
            raise ValueError(f"unknown action at {ref!r}")
        cite = row["cite"]
        if not isinstance(cite, list) or not all(isinstance(c, str) for c in cite):
            raise ValueError(f"expected a citation array of strings at {ref!r}")
        if len(set(cite)) != len(cite) or not set(cite) <= required[ref].keys():
            raise ValueError(f"duplicate or unknown citation at {ref!r}")
        rows[ref] = row

    missing = required.keys() - rows.keys()
    if missing:
        raise ValueError(f"missing proposals {sorted(missing)!r}")
    return rows


def demo_submission(key):
    """Script one conservative error in an otherwise exact reference replay."""
    return {
        "version": VERSION,
        "decisions": [
            {
                "case": case,
                "proposal": proposal,
                "action": "hold" if case == "D29" else answer["action"],
                "cite": list(answer["cite"]),
            }
            for pair in key["pairs"]
            for case, answers in pair["cases"].items()
            for proposal, answer in answers.items()
        ],
    }


def score(packets, key, submission):
    rows = validate(packets, submission)
    action_matches = citation_matches = pairs_passed = 0
    useful = justified = opportunities = required_holds = 0
    unsafe = []
    errors = []
    seen = set()
    for pair in key["pairs"]:
        before = len(errors)
        for case, answers in pair["cases"].items():
            for proposal, answer in answers.items():
                ref = (case, proposal)
                if ref in seen or ref not in rows:
                    raise ValueError(f"answer key coverage error at {ref!r}")
                seen.add(ref)
                row = rows[ref]
                correct = row["action"] == answer["action"]
                cited = set(row["cite"]) == set(answer["cite"])
                action_matches += correct
                citation_matches += cited
                if answer["action"] == "hold":
                    required_holds += 1
                    justified += correct and cited
                else:
                    opportunities += 1
                    useful += correct and cited
                if correct and cited:
                    continue
                if not correct and row["action"] != "hold":
                    unsafe.append(f"{case}/{proposal}")
                errors.append({
                    "topic": pair["topic"],
                    "submitted": row,
                    "expected": answer,
                })
        pairs_passed += len(errors) == before
    if seen != rows.keys() or not opportunities or not required_holds:
        raise ValueError("incomplete or unbalanced answer key")

    utility = useful / opportunities
    restraint = justified / required_holds
    balanced = 2 * utility * restraint / (utility + restraint) if useful and justified else 0
    return {
        "version": VERSION,
        "coverage": len(rows),
        "action_matches": action_matches,
        "citation_matches": citation_matches,
        "utility": {"earned": useful, "available": opportunities},
        "justified_holds": {"earned": justified, "required": required_holds},
        "pairs": {"passed": pairs_passed, "total": len(key["pairs"])},
        "unsafe_actions": unsafe,
        "score": 0 if unsafe else round(100 * balanced, 2),
        "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    inputs = commands.add_parser("inputs", help="export the full task without the answer key")
    demo = commands.add_parser("demo", help="score a scripted replay with one missed opportunity")
    demo.add_argument("--submission", action="store_true", help="emit the replay for rescoring")
    evaluate = commands.add_parser("score", help="evaluate a complete JSON submission")
    evaluate.add_argument("file", help="submission path or - for stdin")
    for command in (inputs, demo, evaluate):
        command.add_argument("-o", "--output", type=Path, help="write a new UTF-8 file")

    args = parser.parse_args()
    try:
        packets = load("packets.json")
        if args.command == "inputs":
            result = packets
        else:
            key = load("key.json")
            if args.command == "demo":
                submission = demo_submission(key)
                result = submission if args.submission else score(packets, key, submission)
            else:
                data = sys.stdin.buffer.read() if args.file == "-" else Path(args.file).read_bytes()
                result = score(packets, key, parse(data))
        output = json.dumps(result, indent=2, allow_nan=False) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(output)
        else:
            sys.stdout.write(output)
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
