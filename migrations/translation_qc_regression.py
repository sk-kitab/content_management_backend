"""Re-run every pilot chapter that contains a foreign-script word through translation v3 and count what is left.

  python -m migrations.translation_qc_regression scan             # list the affected chapters in the pilot
  python -m migrations.translation_qc_regression run [--workers 4]
Output: tmp/translation_v3_regression/results.jsonl
"""
import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
from source.services.translation.languages import get as spec_of  # noqa: E402
from source.services.translation_v3 import guard, pipeline  # noqa: E402

ROOT = Path("tmp/exports/indic_pilot_prod")
OUT = Path("tmp/translation_v3_regression")


def affected() -> list[dict]:
    rows = []
    for p in sorted(ROOT.glob("*/*/A.json")):
        lang, slug = p.parent.parent.name, p.parent.name
        if lang == "english":
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        chs = data if isinstance(data, list) else data.get("chapters", data)
        for c in chs:
            words = guard.foreign_script_words(c.get("content", ""), spec_of(lang))
            if words:
                rows.append({"lang": lang, "slug": slug, "chapter": str(c["chapter"]), "words": words,
                             "old": c["content"]})
    return rows


def one(r: dict) -> dict:
    book = json.loads((ROOT / "english" / f"{r['slug']}.json").read_text(encoding="utf-8"))
    ch = [c for c in book["chapters"] if str(c["chapter"]) == r["chapter"]]
    res = pipeline.run({"title": book.get("title"), "chapters": ch}, r["lang"], allow_draft=True, max_usd=3)
    paras = [p for c in res["chapters"] for p in c["paragraphs"]]
    new_words = [w for p in paras for w in guard.foreign_script_words(p["text"], spec_of(r["lang"]))]
    return {"lang": r["lang"], "slug": r["slug"], "chapter": r["chapter"], "old_words": r["words"],
            "draft_words": [w for p in paras for w in guard.foreign_script_words(p["draft"], spec_of(r["lang"]))],
            "final_words": new_words, "first_pass_unacceptable": res["first_pass"]["unacceptable"],
            "final_unacceptable": res["final"]["unacceptable"], "status": res["final"]["status"],
            "mean": res["final"]["mean"], "cost_usd": res["cost_usd"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["scan", "run"])
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    rows = affected()
    if a.cmd == "scan":
        for r in rows:
            print(r["lang"], r["slug"][:30], r["chapter"], r["words"])
        print(len(rows), "chapters")
        return
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "results.jsonl", "w", encoding="utf-8") as f, ThreadPoolExecutor(a.workers) as ex:
        for res in ex.map(lambda r: _safe(r), rows):
            f.write(json.dumps(res, ensure_ascii=False) + "\n"); f.flush()
            print(res["lang"], res["slug"][:24], res["chapter"], res.get("status") or res.get("error"),
                  "old", len(res.get("old_words", [])), "draft", len(res.get("draft_words", [])),
                  "final", len(res.get("final_words", [])), flush=True)


def _safe(r):
    try:
        return one(r)
    except Exception as e:  # keep the batch going
        return {"lang": r["lang"], "slug": r["slug"], "chapter": r["chapter"], "old_words": r["words"],
                "error": f"{type(e).__name__}: {str(e)[:150]}"}


if __name__ == "__main__":
    main()
