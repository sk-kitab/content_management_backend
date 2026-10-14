-- Translation v2: versioned translations + per-paragraph audit
-- (docs/superpowers/specs/2026-10-14-translation-v2-sarvam-design.md)
-- Apply BEFORE deploying the backend that maps these tables.
CREATE TABLE IF NOT EXISTS translations (
  id             SERIAL PRIMARY KEY,
  linear_id      TEXT NOT NULL,
  language       TEXT NOT NULL,
  version        INT  NOT NULL,
  status         TEXT NOT NULL,
  reasons        JSONB,
  source_hash    TEXT NOT NULL,
  engine_version TEXT NOT NULL,
  scores         JSONB,
  cost_usd       NUMERIC(10,4),
  created_at     TIMESTAMPTZ DEFAULT now(),
  completed_at   TIMESTAMPTZ,
  UNIQUE (linear_id, language, version)
);
CREATE INDEX IF NOT EXISTS translations_latest_idx ON translations (linear_id, language, version DESC);

CREATE TABLE IF NOT EXISTS translation_paragraphs (
  id               SERIAL PRIMARY KEY,
  translation_id   INT NOT NULL REFERENCES translations(id) ON DELETE CASCADE,
  para_id          TEXT NOT NULL,
  kind             TEXT NOT NULL,
  source_hash      TEXT NOT NULL,
  source_text      TEXT NOT NULL,
  sarvam_text      TEXT,
  postedit_text    TEXT,
  final_text       TEXT NOT NULL,
  back_translation TEXT,
  drift            REAL,
  issues           JSONB,
  refined          BOOLEAN DEFAULT false,
  UNIQUE (translation_id, para_id)
);
