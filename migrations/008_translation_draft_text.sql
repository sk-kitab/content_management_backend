-- Translation v2: Gemini 2.5 Pro replaces Sarvam-Translate + Gemini post-edit.
-- The single Gemini translation (before refine) is stored as draft_text; there is no post-edit step any more.
-- Apply BEFORE deploying the backend that maps draft_text.
ALTER TABLE translation_paragraphs RENAME COLUMN sarvam_text TO draft_text;
ALTER TABLE translation_paragraphs DROP COLUMN IF EXISTS postedit_text;
