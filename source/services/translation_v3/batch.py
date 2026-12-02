"""Run translation v3 on the Gemini Batch API (half price, runs on Google's side, laptop can be closed).

How: every model call goes through LLM.gemini(). BatchLLM answers it from a saved-response store; on a miss it
records the request and the run is abandoned for this round. The driver submits all missing requests of all runs
as batch jobs, saves the answers when they finish, and replays the runs. A run replays from the start each time
(pure CPU, deterministic), so the driver can be stopped and restarted at any point: state is two files.

  python -m source.services.translation_v3.batch run  --jobs tmp/translation_v3_rollout_jobs.json --judge gemini-4-argon
  python -m source.services.translation_v3.batch status
"""
import argparse
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from source.services.translation.llm import LLM, CostMeter, LLMError, _default_gemini_factory, _gemini_keys
from source.services.translation_v3 import config, pipeline
from source.services.translation_v3.judge import gemini_runner

DIR = Path(__file__).resolve().parents[3] / "tmp" / "translation_v3_batch"
OUT = Path(__file__).resolve().parents[3] / "tmp" / "translation_v3_rework"
MAX_ATTEMPTS = 3
CHUNK_REQUESTS, CHUNK_BYTES = 400, 12_000_000
DONE_STATES = {"JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"}


class Pending(BaseException):
    """The run needs answers that are not in the store yet. BaseException on purpose: the pipeline's
    `except Exception` / `except LLMError` handlers must not swallow it."""


class Deferred(LLMError):
    """A call that missed the store; the run goes on to the end of its phase so every call of the phase is queued."""


def key_of(model: str, system: str, prompt: str, temperature: float, as_json: bool) -> str:
    return hashlib.sha256(json.dumps([model, system, prompt, temperature, as_json]).encode()).hexdigest()[:32]


class Store:
    def __init__(self, d: Path = DIR):
        d.mkdir(parents=True, exist_ok=True)
        self.dir, self.lock = d, threading.Lock()
        self.answers: dict[str, dict] = {}
        p = d / "answers.jsonl"
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    self.answers[r["key"]] = r
        sp = d / "state.json"
        st = json.loads(sp.read_text()) if sp.exists() else {}
        self.requests: dict[str, dict] = st.get("requests", {})     # key -> request, not answered yet
        self.submitted: dict[str, str] = st.get("submitted", {})    # key -> batch name
        self.attempts: dict[str, int] = st.get("attempts", {})
        self.batches: dict[str, dict] = st.get("batches", {})       # name -> {keys, state, at}

    def save(self) -> None:
        with self.lock:
            (self.dir / "state.json").write_text(json.dumps(
                {"requests": self.requests, "submitted": self.submitted, "attempts": self.attempts,
                 "batches": self.batches}), encoding="utf-8")

    def answer(self, rec: dict) -> None:
        with self.lock:
            self.answers[rec["key"]] = rec
            self.requests.pop(rec["key"], None)
            self.submitted.pop(rec["key"], None)
            with open(self.dir / "answers.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")


class BatchLLM(LLM):
    """One per run. Answers from the store; queues what is missing."""

    def __init__(self, store: Store, meter: CostMeter):
        meter.discount = 0.5
        super().__init__(meter, gemini_factory=lambda k: None)
        self.store, self.missed = store, 0

    def gemini(self, prompt, system, temperature, *, tag, model, _json=False):
        k = key_of(model, system, prompt, temperature, _json)
        a = self.store.answers.get(k)
        if a is None:
            with self.store.lock:
                self.store.requests.setdefault(k, {"key": k, "model": model, "system": system, "prompt": prompt,
                                                   "temperature": temperature, "json": _json})
            self.missed += 1
            if tag.startswith("v3:translate"):     # each chunk depends on the one before: stop at once
                raise Pending()
            raise Deferred("queued")
        self.meter.check()
        if a.get("error"):
            raise LLMError(a["error"])
        self.meter.add(tag, model, a["in"], a["out"], 0.0)
        if a.get("finish") == "MAX_TOKENS":
            raise LLMError("output truncated (MAX_TOKENS)")
        if a.get("text") and a.get("finish") in (None, "STOP"):
            return a["text"]
        raise LLMError(f"unusable response (finish_reason={a.get('finish')})")

    def prefetch(self, calls: list[tuple]) -> None:
        """calls: [(prompt, system, temperature, model)], all JSON. Queue the missing ones, then stop if any were."""
        for prompt, system, temperature, model in calls:
            k = key_of(model, system, prompt, temperature, True)
            if k not in self.store.answers:
                with self.store.lock:
                    self.store.requests.setdefault(k, {"key": k, "model": model, "system": system, "prompt": prompt,
                                                       "temperature": temperature, "json": True})
                self.missed += 1
        self.checkpoint()

    def checkpoint(self) -> None:
        if self.missed:
            raise Pending()


def run_job(store: Store, job: dict, judge_model: str, books: Path) -> dict | None:
    """Replay one (language, book) run. Returns its summary when finished, None when it still waits."""
    lang, slug = job["lang"], job["slug"]
    book = json.loads((books / f"{slug}.json").read_text(encoding="utf-8"))
    llm = BatchLLM(store, CostMeter(max_usd=job.get("max_usd", 6.0)))
    try:
        res = pipeline.run(book, lang, allow_draft=True, llm=llm, judge_runner=gemini_runner(llm, judge_model))
    except Pending:
        return None
    res["judge"] = judge_model
    res["engine_run"] = "batch-api"
    pipeline.write(res, OUT, slug)
    return {"lang": lang, "slug": slug, "status": res["final"]["status"], "paragraphs": res["final"]["paragraphs"],
            "unscored": res["final"]["unscored"], "mean": res["final"]["mean"], "cost_usd": res["cost_usd"]}


def _client():
    return _default_gemini_factory(_gemini_keys()[0])


def collect(store: Store, client) -> int:
    from google.genai import types  # noqa: F401
    got = 0
    for name, b in list(store.batches.items()):
        if b["state"] in DONE_STATES:
            continue
        try:
            job = client.batches.get(name=name)
        except Exception as e:
            print("poll failed", name, str(e)[:120]); continue
        state = job.state.name if hasattr(job.state, "name") else str(job.state)
        if state not in DONE_STATES:
            continue
        b["state"] = state
        keys = b["keys"]
        if state == "JOB_STATE_SUCCEEDED" and job.dest and job.dest.inlined_responses:
            for i, r in enumerate(job.dest.inlined_responses):
                k = (r.metadata or {}).get("key") or keys[i]
                if r.error or not r.response:
                    store.attempts[k] = store.attempts.get(k, 0) + 1
                    store.submitted.pop(k, None)
                    if store.attempts[k] >= MAX_ATTEMPTS:
                        store.answer({"key": k, "error": f"batch error: {str(r.error)[:200]}"})
                    continue
                u = r.response.usage_metadata
                out = (u.candidates_token_count or 0) + (getattr(u, "thoughts_token_count", 0) or 0)
                c = r.response.candidates[0].finish_reason if r.response.candidates else None
                store.answer({"key": k, "text": r.response.text, "in": u.prompt_token_count or 0, "out": out,
                              "finish": None if c is None else getattr(c, "name", str(c))})
                got += 1
            for k in keys:       # any key the batch did not return
                if k in store.submitted and k not in store.answers:
                    store.submitted.pop(k)
        else:
            print("batch", name, state, getattr(job, "error", None))
            for k in keys:
                store.submitted.pop(k, None)
                store.attempts[k] = store.attempts.get(k, 0) + 1
                if store.attempts[k] >= MAX_ATTEMPTS and k not in store.answers:
                    store.answer({"key": k, "error": f"batch {state}"})
    return got


def submit(store: Store, client) -> int:
    from google.genai import types
    todo = [r for k, r in store.requests.items() if k not in store.submitted and k not in store.answers]
    n = 0
    by_model: dict[str, list[dict]] = {}
    for r in todo:
        by_model.setdefault(r["model"], []).append(r)
    for model, reqs in by_model.items():
        chunk, size = [], 0
        for r in reqs + [None]:
            if r is None or len(chunk) >= CHUNK_REQUESTS or size + len(r["prompt"]) + len(r["system"]) > CHUNK_BYTES:
                if chunk:
                    inl = [types.InlinedRequest(contents=c["prompt"], metadata={"key": c["key"]},
                           config=types.GenerateContentConfig(
                               system_instruction=c["system"], temperature=c["temperature"], max_output_tokens=32_768,
                               response_mime_type="application/json" if c["json"] else None)) for c in chunk]
                    try:
                        j = client.batches.create(model=model, src=inl, config=types.CreateBatchJobConfig(
                            display_name=f"tv3-{int(time.time())}-{len(chunk)}"))
                    except Exception as e:
                        print("submit failed", str(e)[:200]); return n
                    store.batches[j.name] = {"keys": [c["key"] for c in chunk], "state": "SUBMITTED", "at": time.time(), "model": model}
                    for c in chunk:
                        store.submitted[c["key"]] = j.name
                    store.save()      # persist right away: a crash must not orphan a paid batch
                    n += len(chunk); print("submitted", j.name, len(chunk), model)
                chunk, size = [], 0
            if r is not None:
                chunk.append(r); size += len(r["prompt"]) + len(r["system"])
    return n


def step(store: Store, jobs: list[dict], judge_model: str, books: Path, client) -> dict:
    got = collect(store, client)
    done, waiting = [], 0
    with ThreadPoolExecutor(8) as ex:
        for job, r in zip(jobs, ex.map(lambda j: run_job(store, j, judge_model, books), jobs)):
            if r: done.append(r)
            else: waiting += 1
    sent = submit(store, client)
    store.save()
    with open(store.dir / "finished.jsonl", "a", encoding="utf-8") as f:
        for r in done:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return {"jobs": len(jobs), "finished_now": len(done), "waiting": waiting, "answers_new": got, "submitted_now": sent,
            "in_flight_batches": sum(1 for b in store.batches.values() if b["state"] not in DONE_STATES)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "status"])
    ap.add_argument("--jobs", default="tmp/translation_v3_rollout_jobs.json")
    ap.add_argument("--books", default="tmp/exports/indic_pilot_prod/english")
    ap.add_argument("--judge", default="gemini-4-argon")
    ap.add_argument("--poll", type=int, default=120)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--state-dir", default=None)
    a = ap.parse_args()
    config.CHUNK_WORDS = 2500       # batch output cap is 32k tokens: smaller translate calls
    store, client = Store(Path(a.state_dir) if a.state_dir else DIR), _client()
    if a.cmd == "status":
        print({"answers": len(store.answers), "queued": len(store.requests), "in_flight": len(store.submitted)})
        return
    all_jobs = json.loads(Path(a.jobs).read_text())
    while True:
        jobs = [j for j in all_jobs if not (OUT / j["lang"] / f"{j['slug']}.json").exists()]
        if not jobs:
            print("all runs finished"); return
        print(time.strftime("%H:%M:%S"), step(store, jobs, a.judge, Path(a.books), client), flush=True)
        if a.once:
            return
        time.sleep(a.poll)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import tmp._dnsfix  # noqa: F401
    from dotenv import load_dotenv
    load_dotenv()
    main()
