#!/usr/bin/env python3
"""Generate ready-to-paste prompts and output folders for the AI metadata test.

Run from the repository root:

    python docs/ai-metadata-benchmark/generate_prompts.py

By default this writes to the visible working folder:

    <repo-root>/ai-metadata-outputs/
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = REPO_ROOT / "ai-metadata-outputs"

KGS = [
    ("dbpedia-wikipedia-kg-all-languages", "https://dbpedia.org"),
    ("dblp", "https://drops.dagstuhl.de/entities/collection/dblp"),
    ("caligraph", "https://github.com/nheist/CaLiGraph"),
    ("chebi", "https://www.ebi.ac.uk/chebi/"),
    ("eobs-kg", "https://doi.org/10.34740/kaggle/ds/10081642"),
]

MODELS = ["chatgpt-free", "gemini-free", "deepseek-free"]

PROMPT_START = "You are drafting a first `metadata.yaml` record for the DBpedia KG Catalog."


def extract_prompt(template: str) -> str:
    start = template.find(PROMPT_START)
    if start == -1:
        raise ValueError(f"Prompt template does not contain: {PROMPT_START!r}")
    body = template[start:].strip() + "\n"
    for placeholder in ("{{KG_ID}}", "{{HOMEPAGE_URL}}"):
        if placeholder not in body:
            raise ValueError(f"Prompt template does not contain: {placeholder}")
    return body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output root for generated prompts and folders",
    )
    args = parser.parse_args()

    prompt_template_path = Path(__file__).with_name("prompt.md")
    template = prompt_template_path.read_text(encoding="utf-8")
    prompt_body = extract_prompt(template)

    output = args.output.expanduser().resolve()
    prompts_dir = output / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)

    for model in MODELS:
        (output / model).mkdir(parents=True, exist_ok=True)

    for kg_id, homepage in KGS:
        prompt = prompt_body.replace("{{KG_ID}}", kg_id).replace(
            "{{HOMEPAGE_URL}}", homepage
        )
        prompt_path = prompts_dir / f"{kg_id}.txt"
        prompt_path.write_text(prompt, encoding="utf-8")

        for model in MODELS:
            yaml_path = output / model / f"{kg_id}.yaml"
            if not yaml_path.exists():
                yaml_path.write_text("", encoding="utf-8")

    run_info_target = output / "run-info.md"
    if not run_info_target.exists():
        run_info_lines = [
            "# Run information",
            "",
            "One row per generation. Raw model output is saved locally by the tester in",
            "the matching `<model-slug>/<kg-id>.yaml` file before validation.",
            "",
            "- **Model slug:** `chatgpt-free`, `gemini-free`, or `deepseek-free`.",
            "- **Reported model label:** exact model/version shown in the UI.",
            "- **Browsing:** `on`, `off`, or `pasted homepage`.",
            "- **Date:** UTC date of the run.",
            "- **Notes:** formatting artifacts, truncation, refusal, or errors.",
            "",
            "| Model slug | Reported model label | Date (UTC) | KG | Browsing | Output file | Notes |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for model in MODELS:
            for kg_id, _ in KGS:
                run_info_lines.append(
                    f"| {model} | | | {kg_id} | | {model}/{kg_id}.yaml | |"
                )
        run_info_target.write_text(
            "\n".join(run_info_lines) + "\n", encoding="utf-8"
        )

    print(f"Output root: {output}")
    print(f"Prompts:     {prompts_dir}")
    print()
    print("Open one prompt from the prompts folder, paste it into the listed chats,")
    print("and save each raw response into the matching model/KG-id.yaml file.")
    print()
    for kg_id, _ in KGS:
        print(f"  prompts/{kg_id}.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
