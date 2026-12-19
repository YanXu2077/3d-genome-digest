"""Validate a read-only model's choices or select clear 3D-genome matches offline."""

import json
import os
import re
import sys
from pathlib import Path

KINDS = {"bioRxiv": "preprint", "PubMed": "journal"}
NO_AI = "暂无 AI 点评"
# Only strong, explicit spatial signals in a title. A Hi-C assembly, CTCF
# binding, or incidental mention in an abstract alone is not enough.
SPATIAL = re.compile(
    r"\b(?:3d genom(?:e|ic)s?|3d chromatin|three dimensional (?:genome|chromatin)|"
    r"(?:chromatin|chromosom(?:e|al)|genome|genomic) (?:loops?|looping|architecture|"
    r"organization|organisation|conformation|topology|contacts?|folding)|"
    r"loop extrusion|topologically associating domains?|"
    r"enhancer promoter (?:loops?|looping|contacts?|interactions?))\b"
)
ASSAY = re.compile(r"\b(?:hi c|micro c|hichip|capture c)\b")
BOUNDARY = re.compile(r"\b(?:tads?|boundar(?:y|ies)|chromatin loops?|contact maps?|compartments?)\b")
ASSEMBLY = re.compile(r"\b(?:assembl(?:y|ies)|scaffolding)\b")
ACCESS = re.compile(r"\b(?:atac seq|scatac seq|dnase seq|chromatin accessibility)\b")


def words(s):
    return re.sub(r"[\W_]+", " ", s.casefold())


def fallback(papers):
    # Keep input order (topic score then date) as the tiebreaker. A possible
    # paired dataset merits inspection, but never label it paired by keyword.
    best = {}
    for p in papers:
        if not p.get("abstract", "").strip():
            continue
        title = words(p["title"])
        if ASSEMBLY.search(title):
            continue
        if not (SPATIAL.search(title) or (ASSAY.search(title) and BOUNDARY.search(title))):
            continue
        text = title + " " + words(p["abstract"])
        priority = bool(ACCESS.search(text) and ASSAY.search(text))
        kind = KINDS[p["source"]]
        if kind not in best or priority > best[kind][0]:
            best[kind] = (priority, p["doi"])
    return {kind: (doi, None, NO_AI) for kind, (_, doi) in best.items()}


def validate(raw, papers):
    data = json.loads(raw)
    if type(data) is not dict or type(data.get("picks")) is not list:
        raise ValueError("invalid response")
    result = {}
    for pick in data["picks"]:
        idx, tier, note = pick["id"], pick["tier"], pick["commentary"]
        if type(idx) is not int or not 1 <= idx <= len(papers):
            raise ValueError("invalid paper id")
        paper = papers[idx - 1]
        kind = KINDS[paper["source"]]
        if kind in result or type(tier) is not int or tier not in (1, 2, 3):
            raise ValueError("invalid source count or tier")
        if (not isinstance(note, str) or not 5 <= len(note.strip()) <= 1200
                or not re.search(r"[\u4e00-\u9fff]", note) or "hansen" in note.casefold()
                or re.search(r"https?://|www[.]", note, re.I)):
            raise ValueError("invalid commentary")
        result[kind] = (paper["doi"], tier, note.strip())
    return result  # An intentional empty selection is final.


def error_category():
    # Keep raw model output, tool content and credentials out of public logs.
    try:
        messages = json.loads((Path(os.environ["RUNNER_TEMP"]) / "claude-execution-output.json").read_text())
        result = next(m for m in reversed(messages) if m.get("type") == "result")
        detail = str(result.get("result", "")) + str(result.get("errors", ""))
        for pattern, label in (
            ("rate.limit|quota|usage.limit|hit your limit|429", "rate/usage limit"),
            ("login|unauthorized|authentication|oauth|401", "authentication"),
            ("too long|too large|context.window|context.length", "context limit"),
            ("overloaded|529|503", "upstream unavailable"),
            ("max.turns", "turn limit"),
        ):
            if re.search(pattern, detail, re.I):
                return label
    except (OSError, ValueError, KeyError, AttributeError, StopIteration, TypeError):
        pass
    return "no valid model result"


def main():
    papers = json.loads(Path("/tmp/papers.json").read_text())["papers"]
    if sys.argv[1] == "prepare":
        # IDs are local and stable. Keep abstracts as data, one paper per line.
        with Path(".digest-candidates.jsonl").open("w", encoding="utf-8") as out:
            for idx, paper in enumerate(papers, 1):
                row = {k: paper[k] for k in ("source", "title", "abstract")}
                print(json.dumps(dict(id=idx, **row), ensure_ascii=False), file=out)
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print(f"count={len(papers)}", file=out)
        return

    mode = "no candidates"
    picks = {}
    if papers:
        try:
            if os.environ.get("CLAUDE_OUTCOME") != "success":
                raise ValueError("model failed")
            picks = validate(os.environ.get("CLAUDE_PICKS", ""), papers)
            mode = "AI"
        except (ValueError, KeyError, TypeError):
            mode = "abstract only"
            print(f"::warning::Using strict title matching ({error_category()})")
            picks = fallback(papers)
    for kind in KINDS.values():
        doi, tier, note = picks.get(kind, ("", None, ""))
        for key, value in (("doi", doi), ("tier", str(tier or "")), ("commentary", note)):
            Path(f"/tmp/{kind}_{key}.txt").write_text(value, encoding="utf-8")
    print(f"Curation: {mode}, selected: {', '.join(sorted(picks)) or 'none'}")


if __name__ == "__main__":
    main()
