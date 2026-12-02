"""Run translation v3 on EXISTING pilot translations: judge them, then improve what is below the bar.

  python -m migrations.translation_v3_rework wrong-words  [--workers 3]   # the 23 chapters holding foreign-script words
  python -m migrations.translation_v3_rework not-ready    [--workers 3]   # pairs the pilot gate did not ship (+ 2 failed)
Output: tmp/translation_v3_rework/<mode>.jsonl (one summary per run) and per-book result files for not-ready.
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
from source.services.translation.languages import get as spec_of  # noqa: E402
from source.services.translation.llm import LLM, CostMeter  # noqa: E402
from source.services.translation_v3 import guard, pipeline  # noqa: E402
from source.services.translation_v3.judge import gemini_runner  # noqa: E402
from migrations.translation_qc_regression import ROOT, affected  # noqa: E402

OUT = Path("tmp/translation_v3_rework")


def _english(slug: str) -> dict:
    return json.loads((ROOT / "english" / f"{slug}.json").read_text(encoding="utf-8"))


def _existing(lang: str, slug: str) -> list[dict] | None:
    p = ROOT / lang / slug / "A.json"
    if not p.exists():
        return None
    d = json.loads(p.read_text(encoding="utf-8"))
    return d if isinstance(d, list) else d.get("chapters", d)


def _words(res: dict, lang: str, key: str) -> int:
    return sum(len(guard.foreign_script_words(p[key], spec_of(lang)))
               for c in res["chapters"] for p in c["paragraphs"])


JUDGE: dict = {}


def run_one(job: dict) -> dict:
    lang, slug = job["lang"], job["slug"]
    book = _english(slug)
    if job.get("chapter") is not None:
        book = {"title": book.get("title"), "chapters": [c for c in book["chapters"] if str(c["chapter"]) == job["chapter"]]}
    kw = {}
    if JUDGE.get("gemini"):     # Gemini judge: build the LLM here so the judge's cost lands on the same meter
        llm = LLM(CostMeter(max_usd=job.get("max_usd", 4.0)))
        kw = {"llm": llm, "judge_runner": gemini_runner(llm, JUDGE["gemini"])}
    res = pipeline.run(book, lang, allow_draft=True, max_usd=job.get("max_usd", 4.0), existing=_existing(lang, slug), **kw)
    if job.get("save"):
        pipeline.write(res, OUT, slug)
    return {**{k: job[k] for k in ("lang", "slug") if k in job}, "chapter": job.get("chapter"),
            "source": sorted({c["source"] for c in res["chapters"]}),
            "paragraphs": res["final"]["paragraphs"], "unscored": res["final"]["unscored"],
            "foreign_words_before": _words(res, lang, "draft"), "foreign_words_after": _words(res, lang, "text"),
            "unacceptable_before": res["first_pass"]["unacceptable"], "unacceptable_after": res["final"]["unacceptable"],
            "guard_before": res["first_pass"]["guard_failures"], "guard_after": res["final"]["guard_failures"],
            "mean_before": res["first_pass"]["mean"], "mean_after": res["final"]["mean"],
            "status": res["final"]["status"], "cost_usd": res["cost_usd"]}


def _judge_failed(lang: str, slug: str) -> bool:
    """True when an earlier run of this book has unscored paragraphs or failed comparisons (judge outage)."""
    p = OUT / lang / f"{slug}.json"
    if not p.exists():
        return True
    r = json.loads(p.read_text(encoding="utf-8"))
    ps = [x for c in r["chapters"] for x in c["paragraphs"]]
    return r["final"]["unscored"] > 0 or any("comparison failed" in h["reason"] for x in ps for h in x["history"])


def jobs(mode: str) -> list[dict]:
    if mode == "cms":   # pilot rows that are in the CMS today (tmp/translation_v3_cms_jobs.json), minus finished valid runs
        js = json.loads(Path("tmp/translation_v3_cms_jobs.json").read_text(encoding="utf-8"))
        return [j for j in js if _judge_failed(j["lang"], j["slug"])]
    if mode == "rollout":   # Rajesh's list: tmp/translation_v3_rollout_jobs.json (built by tmp/rollout_prep.py), skip finished books
        js = json.loads(Path("tmp/translation_v3_rollout_jobs.json").read_text(encoding="utf-8"))
        return [j for j in js if not (OUT / j["lang"] / f"{j['slug']}.json").exists()]
    if mode == "retry":
        return [j for j in jobs("not-ready") if _judge_failed(j["lang"], j["slug"])]
    if mode == "wrong-words":
        return [{"lang": r["lang"], "slug": r["slug"], "chapter": r["chapter"]} for r in affected()]
    rep = json.loads((ROOT / "report.json").read_text(encoding="utf-8"))
    out = [{"lang": b["lang"], "slug": b["slug"], "save": True} for b in rep["books"] if not b["ship_ready"]]
    out += [{"lang": f["lang"], "slug": f["slug"], "save": True, "max_usd": 6.0} for f in rep["failures"]]
    return out


def _safe(job: dict) -> dict:
    try:
        return run_one(job)
    except Exception as e:  # keep the batch going
        return {**job, "error": f"{type(e).__name__}: {str(e)[:200]}"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["wrong-words", "not-ready", "retry", "cms", "rollout"])
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--gemini-judge", default=None, metavar="MODEL", help="judge with this Gemini model, not Opus")
    a = ap.parse_args()
    JUDGE["gemini"] = a.gemini_judge
    OUT.mkdir(parents=True, exist_ok=True)
    js = jobs(a.mode)
    print(len(js), "runs", flush=True)
    with open(OUT / f"{a.mode}.jsonl", "a", encoding="utf-8") as f, ThreadPoolExecutor(a.workers) as ex:
        for r in ex.map(_safe, js):
            f.write(json.dumps(r, ensure_ascii=False) + "\n"); f.flush()
            print(r.get("lang"), str(r.get("slug"))[:26], r.get("chapter"), r.get("status") or r.get("error"),
                  "foreign", r.get("foreign_words_before"), "->", r.get("foreign_words_after"),
                  "unacc", r.get("unacceptable_before"), "->", r.get("unacceptable_after"), flush=True)


if __name__ == "__main__":
    main()
