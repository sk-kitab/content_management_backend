"""python -m source.services.translation_v3 --book tmp/exports/indic_pilot_prod/english/meditation.json --lang tamil

Runs one book in one language. Uses a draft rulebook only with --allow-draft (test runs)."""
import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from source.services.translation_v3 import config, pipeline


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--book", required=True, help="JSON file: {title, chapters: [{chapter, title, content}]}")
    ap.add_argument("--lang", required=True, choices=config.DEFAULT_LANGUAGES)
    ap.add_argument("--model", help=f"Gemini model (default {config.DEFAULT_MODEL})")
    ap.add_argument("--allow-draft", action="store_true", help="use a rulebook that is not signed off")
    ap.add_argument("--max-usd", type=float, default=5.0)
    ap.add_argument("--max-chapters", type=int)
    ap.add_argument("--out", default=str(config.OUT_DIR))
    a = ap.parse_args()
    book = json.loads(Path(a.book).read_text(encoding="utf-8"))
    result = pipeline.run(book, a.lang, allow_draft=a.allow_draft, model=a.model, max_usd=a.max_usd,
                          max_chapters=a.max_chapters)
    path = pipeline.write(result, Path(a.out), Path(a.book).stem)
    f = result["final"]
    print(f"{a.lang} {Path(a.book).stem}: {f['status']}  paragraphs {f['paragraphs']}  "
          f"unacceptable {result['first_pass']['unacceptable']} -> {f['unacceptable']}  "
          f"mean {f['mean']}  cost ${result['cost_usd']}  -> {path}")


if __name__ == "__main__":
    main()
