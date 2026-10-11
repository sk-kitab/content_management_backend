"""Pilot report: report.json for machines, a self-contained report.html for people."""
import html
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

from source.services.translation import judge
from source.services.translation.checks import BAND
from source.services.translation.pilot import PilotResult, Store

ROUTES = ("A", "B", "C")
COVERAGE_LABEL = "Agreement with current English summary's key ideas (favours route A by construction)"


def _hard_ok(results: list[dict]) -> bool:
    return all(r["passed"] for r in results if r["hard"])


def _book_entry(store: Store, book, spec) -> dict | None:
    lang, slug = spec.key, book.slug
    if not store.has(lang, slug, "A.scores.json"):
        return None
    results = store.read(lang, slug, "A.checks.json")["results"]
    if store.has(lang, slug, "A.length.json"):
        results = results + store.read(lang, slug, "A.length.json")
    scores = store.read(lang, slug, "A.scores.json")
    review = store.read(lang, slug, "A.review.json") if store.has(lang, slug, "A.review.json") else {}
    ok = _hard_ok(results)
    return {"lang": lang, "slug": slug, "title": book.title, "checks": results, "checks_passed": ok,
            "mean": scores["mean"], "min": scores["min"], "issues": scores["issues"],
            "review_applied": len(review.get("applied", [])), "review_unapplied": review.get("unapplied", []),
            "ship_ready": judge.ship_ready(ok, scores), "md": f"{lang}/{slug}/A.md"}


def _comparison(store: Store, books, spec) -> dict:
    pairs: dict[str, dict] = {}
    free: dict[str, list] = {r: [] for r in ROUTES}
    coverage: dict[str, list] = {r: [] for r in ROUTES}
    route_checks = {r: {"checked": 0, "passed": 0, "failed_checks": {}} for r in ROUTES}
    for b in books:
        lang, slug = spec.key, b.slug
        if store.has(lang, slug, "compare.json"):
            for key, cmp in store.read(lang, slug, "compare.json").items():
                x, y = key.split("-")
                agg = pairs.setdefault(key, {m: {x: 0, y: 0, "tie": 0} for m in judge.CMP_METRICS})
                for m, w in cmp["winners"].items():
                    agg[m][w] += 1
        for r in ROUTES:
            if store.has(lang, slug, f"{r}.checks.json"):
                results = store.read(lang, slug, f"{r}.checks.json")["results"]
                rc = route_checks[r]
                rc["checked"] += 1
                rc["passed"] += _hard_ok(results)
                for c in results:
                    if c["hard"] and not c["passed"]:
                        rc["failed_checks"][c["name"]] = rc["failed_checks"].get(c["name"], 0) + 1
            if store.has(lang, slug, f"{r}.free.json"):
                free[r].append(store.read(lang, slug, f"{r}.free.json")["scores"])
            if store.has(lang, slug, f"{r}.coverage.json"):
                coverage[r].append(store.read(lang, slug, f"{r}.coverage.json")["coverage"])
    return {"pairs": pairs,
            "free": {r: {m: round(statistics.mean(s[m]["score"] for s in rows), 2) for m in judge.FREE_METRICS}
                     for r, rows in free.items() if rows},
            "coverage": {r: round(statistics.mean(v), 3) for r, v in coverage.items() if v},
            "route_checks": {r: rc for r, rc in route_checks.items() if rc["checked"]}}


def _cost_per_output(cost_by_tag: dict | None, langs, slugs: list[str]) -> dict[str, float]:
    """Mean USD per (language, book) output for each route, over the comparison books only."""
    if not cost_by_tag:
        return {}
    usd: dict[tuple, float] = {}
    for tag, row in cost_by_tag.items():
        parts = tag.split(":")
        if len(parts) < 4 or parts[:2] == ["judge", "cmp"]:
            continue
        route = parts[1] if parts[0] == "judge" else parts[0]
        usd[(route, parts[2], parts[3])] = usd.get((route, parts[2], parts[3]), 0.0) + row["usd"]
    out = {}
    for r in ROUTES:
        vals = [usd.get((r, spec.key, slug), 0.0) for spec in langs for slug in slugs]
        if any(usd.get((r, spec.key, slug)) for spec in langs for slug in slugs):
            out[r] = round(statistics.mean(vals), 4)
    return out


def _reliability(store: Store, books, langs) -> list[dict]:
    out = []
    for spec in langs:
        for b in books:
            if store.has(spec.key, b.slug, "A.scores.rerun.json"):
                a = store.read(spec.key, b.slug, "A.scores.json")["mean"]
                r = store.read(spec.key, b.slug, "A.scores.rerun.json")["mean"]
                diffs = {m: round(r[m] - a[m], 2) for m in judge.SCORE_METRICS}
                out.append({"lang": spec.key, "slug": b.slug, "diffs": diffs,
                            "flagged": any(abs(d) > 1 for d in diffs.values())})
    return out


def build_report(store: Store, books, langs, result: PilotResult, medians: dict, hindi_ratios: list[float],
                 cost_by_route: dict, judge_model: str, same_model_judge: bool,
                 cost_by_tag: dict | None = None, part1_books=None) -> dict:
    """part1_books: the books route A was expected to finish for (default: all `books`)."""
    entries = [e for spec in langs for b in books if (e := _book_entry(store, b, spec))]
    overview = {}
    for spec in langs:
        mine = [e for e in entries if e["lang"] == spec.key]
        overview[spec.key] = {
            "books": len(mine), "ship_ready": sum(e["ship_ready"] for e in mine),
            "checks_passed": sum(e["checks_passed"] for e in mine),
            "mean": {m: round(statistics.mean(e["mean"][m] for e in mine), 2) for m in judge.SCORE_METRICS} if mine else {},
        }
    expected = books if part1_books is None else part1_books
    missing = [{"lang": spec.key, "slug": b.slug} for spec in langs for b in expected
               if not store.has(spec.key, b.slug, "A.scores.json")]
    calibration = {k: {"median": round(v, 3), "band": [round(v * (1 - BAND), 3), round(v * (1 + BAND), 3)]}
                   for k, v in medians.items()}
    if hindi_ratios:
        calibration["hindi_reference"] = {"median": round(statistics.median(hindi_ratios), 3), "n": len(hindi_ratios)}
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "judge_model": judge_model, "same_model_judge": same_model_judge,
        "overview": overview, "books": entries,
        "comparison": {spec.key: _comparison(store, books, spec) for spec in langs},
        "cost_by_route": cost_by_route,
        "cost_per_output": _cost_per_output(cost_by_tag, langs, result.compare_books),
        "budget_hit": result.budget_hit, "missing": missing, "calibration": calibration,
        "reliability": _reliability(store, books, langs),
        "failures": [{k: v for k, v in f.items() if k != "trace"} for f in result.failures],
        "swaps": result.swaps, "compare_books": result.compare_books,
    }


def _e(v) -> str:
    return html.escape(str(v))


def _table(head: list[str], rows: list[list]) -> str:
    th = "".join(f"<th>{_e(h)}</th>" for h in head)
    trs = "".join("<tr>" + "".join(f"<td>{_e(c)}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>"


def render_html(rep: dict) -> str:
    judge_note = "same-model judge (Gemini grading Gemini)" if rep["same_model_judge"] else "independent judge"
    parts = []
    if rep.get("budget_hit") or rep.get("missing"):
        gone = ", ".join(f"{m['lang']}/{m['slug']}" for m in rep.get("missing", [])) or "none"
        parts.append(f"<p class=\"banner\"><strong>Partial run:</strong> "
                     f"{'the --max-usd cap was reached. ' if rep.get('budget_hit') else ''}"
                     f"Route A has no scores for: {_e(gone)}. Re-run to continue.</p>")
    parts += [f"<h1>Indic translation pilot</h1><p>Judge: {_e(rep['judge_model'])} — {_e(judge_note)}. "
              f"Generated {_e(rep['generated_at'])}.</p>", "<h2>Overview</h2>"]
    parts.append(_table(["Language", "Books", "Ship-ready", "Checks passed", *judge.SCORE_METRICS],
                        [[k, v["books"], v["ship_ready"], v["checks_passed"],
                          *[v["mean"].get(m, "") for m in judge.SCORE_METRICS]] for k, v in rep["overview"].items()]))
    parts.append(_table(["Route", "USD", "Input tokens", "Output tokens", "Minutes", "Calls"],
                        [[r, round(c["usd"], 2), c["input_tokens"], c["output_tokens"], round(c["seconds"] / 60, 1),
                          c["calls"]] for r, c in rep["cost_by_route"].items()]))
    if rep.get("cost_per_output"):
        parts.append("<h3>USD per book×language, comparison books</h3>")
        parts.append(_table(["Route", "Mean USD per output"], [[r, v] for r, v in rep["cost_per_output"].items()]))
    parts.append("<h2>Per book</h2>")
    for e in rep["books"]:
        failed = [c["name"] for c in e["checks"] if not c["passed"]]
        parts.append(f"<details><summary>{_e(e['lang'])} — {_e(e['title'])} — "
                     f"{'ship-ready' if e['ship_ready'] else 'not ready'}"
                     f"{' — failed: ' + _e(', '.join(failed)) if failed else ''}</summary>")
        parts.append(_table(["Metric", "Mean", "Min"], [[m, e["mean"][m], e["min"][m]] for m in judge.SCORE_METRICS]))
        parts.append(_table(["Check", "Passed", "Value", "Threshold", "Hard"],
                            [[c["name"], c["passed"], c["value"], c["threshold"], c["hard"]] for c in e["checks"]]))
        parts.append(_table(["Chapter", "Metric", "Quote", "Problem", "Fix"],
                            [[i.get("chapter"), i.get("metric"), i.get("quote"), i.get("problem"),
                              i.get("suggested_fix")] for i in e["issues"]]))
        parts.append(f"<p>Review rewrites applied: {e['review_applied']}, unapplied: {len(e['review_unapplied'])}. "
                     f"Output: <a href=\"{_e(e['md'])}\">{_e(e['md'])}</a></p></details>")
    parts.append("<h2>Route comparison</h2>")
    parts.append(f"<p>{_e(COVERAGE_LABEL)}. Route A is the translation of that summary, so it scores well here by design.</p>")
    for lang, cmp in rep["comparison"].items():
        parts.append(f"<h3>{_e(lang)}</h3>")
        for key, metrics in cmp["pairs"].items():
            x, y = key.split("-")
            parts.append(_table([f"{key} metric", f"{x} wins", f"{y} wins", "tie"],
                                [[m, w[x], w[y], w["tie"]] for m, w in metrics.items()]))
        if cmp.get("route_checks"):
            parts.append("<h4>Route checks (comparison books)</h4>")
            parts.append(_table(["Route", "Checked", "Passed", "Failed hard checks"],
                                [[r, rc["checked"], rc["passed"], rc["failed_checks"] or ""]
                                 for r, rc in cmp["route_checks"].items()]))
        parts.append(_table(["Route", *judge.FREE_METRICS, COVERAGE_LABEL],
                            [[r, *[cmp["free"].get(r, {}).get(m, "") for m in judge.FREE_METRICS],
                              cmp["coverage"].get(r, "")] for r in ROUTES]))
    parts.append("<h2>Calibration</h2>")
    parts.append(_table(["Language", "Median length ratio", "Band / n"],
                        [[k, v["median"], v.get("band", v.get("n"))] for k, v in rep["calibration"].items()]))
    parts.append("<h2>Judge reliability</h2>")
    parts.append(_table(["Language", "Book", "Score change per metric", "Flagged (>1 point)"],
                        [[r["lang"], r["slug"], r["diffs"], r["flagged"]] for r in rep["reliability"]]))
    parts.append("<h2>Failures</h2>")
    parts.append(_table(["Step", "Language", "Book", "Error"],
                        [[f["step"], f["lang"], f["slug"], f["error"]] for f in rep["failures"]]))
    parts.append(_table(["Skipped comparison book", "Reason"], [[s["skipped"], s["reason"]] for s in rep["swaps"]]))
    style = ("body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;"
             "background:#fff;color:#1a1a1a}table{border-collapse:collapse;margin:8px 0 16px;width:100%;"
             "display:block;overflow-x:auto}td,th{border:1px solid #ddd;padding:4px 8px;text-align:left;"
             "vertical-align:top}th{background:#f4f4f4}details{margin:6px 0}.banner{background:#fff3cd;border:1px solid #e0a800;padding:8px 12px}summary{cursor:pointer}")
    return (f"<!doctype html><html><head><meta charset=\"utf-8\"><meta name=\"viewport\" "
            f"content=\"width=device-width,initial-scale=1\"><title>Indic Pilot Report</title>"
            f"<style>{style}</style></head><body>{''.join(parts)}</body></html>")


def write_report(store: Store, rep: dict) -> tuple[Path, Path]:
    store.root.mkdir(parents=True, exist_ok=True)
    j, h = store.root / "report.json", store.root / "report.html"
    j.write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    h.write_text(render_html(rep))
    return j, h
