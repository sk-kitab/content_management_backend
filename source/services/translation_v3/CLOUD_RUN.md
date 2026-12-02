# Cloud pass for the translation v3 batch run

One pass (idempotent, safe to repeat; state = `tmp/translation_v3_batch/{state.json,answers.jsonl}`, results = `tmp/translation_v3_rework/<lang>/<slug>.{json,md}`):

1. `git pull --rebase origin feat/translation-v3-batch`
2. `pip install google-genai python-dotenv` (plus `requirements.txt` if imports fail). Needs env `GOOGLE_GENAI_API_KEY`.
3. `python -m source.services.translation_v3.batch run --once --poll 0`
4. `git add tmp/translation_v3_batch tmp/translation_v3_rework && git commit -m "v3 batch pass" && git push origin feat/translation-v3-batch` (if the push is rejected: pull --rebase, retry once).
5. Stop when the pass prints `all runs finished`.

Do not run two passes at once. Jobs: `tmp/translation_v3_batch_jobs.json`; English sources: `tmp/exports/indic_pilot_prod/english/`.
Loading results into the CMS is a separate step done locally (`migrations/translation_v3_to_cms.py`), not here.
