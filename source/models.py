# backend/models.py
from datetime import datetime
from sqlalchemy import String, Boolean, Integer, Float, DateTime, Text, func, ForeignKey, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from source.database import Base

class Summary(Base):
    __tablename__ = "summaries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    linear_id: Mapped[str] = mapped_column(String, nullable=False)
    language: Mapped[str] = mapped_column(String, nullable=False, default="english")

    title: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String)
    book_path: Mapped[str | None] = mapped_column(Text)
    top_150: Mapped[bool] = mapped_column(Boolean, default=False)

    initial_summary: Mapped[str | None] = mapped_column(Text)
    final_summary: Mapped[str | None] = mapped_column(Text)
    summary_chapters: Mapped[dict | None] = mapped_column(JSONB)

    hindi_title: Mapped[str | None] = mapped_column(Text)
    hindi_author: Mapped[str | None] = mapped_column(Text)
    hindi_summary: Mapped[str | None] = mapped_column(Text)
    hindi_chapters: Mapped[dict | None] = mapped_column(JSONB)
    hindi_improved: Mapped[bool] = mapped_column(Boolean, default=False)
    hindi_restructured: Mapped[bool] = mapped_column(Boolean, default=False)

    status: Mapped[str | None] = mapped_column(String, default="draft")
    copyright_status: Mapped[str | None] = mapped_column(String)
    violations_count: Mapped[int] = mapped_column(Integer, default=0)
    restructured: Mapped[bool] = mapped_column(Boolean, default=False)
    summarisation_status: Mapped[str | None] = mapped_column(String)
    copyright_report: Mapped[dict | None] = mapped_column(JSONB)
    copyright_revised_summary: Mapped[str | None] = mapped_column(Text)
    pdf_supabase_path: Mapped[str | None] = mapped_column(Text)

    voice_status: Mapped[str] = mapped_column(String, default="source")
    voice_id: Mapped[str | None] = mapped_column(String)
    voice_name: Mapped[str | None] = mapped_column(String)
    voice_text_chapters: Mapped[dict | None] = mapped_column(JSONB)

    audio_url: Mapped[str | None] = mapped_column(Text)
    audio_chapter_urls: Mapped[dict | None] = mapped_column(JSONB)
    audio_engine: Mapped[str] = mapped_column(String, default="legacy", server_default="legacy")
    audio_qc_report: Mapped[dict | None] = mapped_column(JSONB)
    supabase_uploaded: Mapped[bool] = mapped_column(Boolean, default=False)
    is_uploaded: Mapped[bool] = mapped_column(Boolean, default=False)

    average_rating: Mapped[float | None] = mapped_column(Float)
    rating_count: Mapped[int] = mapped_column(Integer, default=0)
    review_count: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    voice_text_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    audio_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Review(Base):
    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    linear_id: Mapped[str] = mapped_column(String, nullable=False)
    language: Mapped[str] = mapped_column(String, nullable=False, default="english")
    rating: Mapped[float | None] = mapped_column(Float)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    reviewer_id: Mapped[str | None] = mapped_column(String)
    feedback_details: Mapped[dict | None] = mapped_column(JSONB)
    assignment_status: Mapped[str | None] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PipelineJob(Base):
    __tablename__ = "pipeline_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    linear_id: Mapped[str] = mapped_column(String, nullable=False)
    language: Mapped[str] = mapped_column(String, nullable=False)
    job_type: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, default="pending")
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Journey(Base):
    __tablename__ = "journeys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    linear_id: Mapped[str | None] = mapped_column(String)
    linear_issue_id: Mapped[str | None] = mapped_column(String)
    linear_assignee: Mapped[str | None] = mapped_column(String)
    language: Mapped[str] = mapped_column(Text, default="english", server_default="english")

    journey_title: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str | None] = mapped_column(Text)
    transformation: Mapped[str | None] = mapped_column(Text)
    categories: Mapped[str | None] = mapped_column(Text)
    theme: Mapped[str | None] = mapped_column(Text)
    heartfulness_text: Mapped[str | None] = mapped_column(Text)
    source_csv: Mapped[str | None] = mapped_column(Text)
    row_number: Mapped[int | None] = mapped_column(Integer)

    tagline: Mapped[str | None] = mapped_column(Text)
    overview: Mapped[str | None] = mapped_column(Text)
    cover_page: Mapped[str | None] = mapped_column(Text)
    duration: Mapped[int | None] = mapped_column(Integer)

    status: Mapped[str] = mapped_column(Text, default="source")
    narration_text: Mapped[str | None] = mapped_column(Text)
    output_sections: Mapped[dict | None] = mapped_column(JSONB)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    narration_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JourneyBook(Base):
    __tablename__ = "journey_books"
    __table_args__ = (UniqueConstraint("journey_id", "summary_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    journey_id: Mapped[int] = mapped_column(Integer, ForeignKey("journeys.id", ondelete="CASCADE"), nullable=False)
    summary_id: Mapped[int] = mapped_column(Integer, ForeignKey("summaries.id"), nullable=False)
    book_order: Mapped[int] = mapped_column(Integer, default=0)
    search_title: Mapped[str | None] = mapped_column(Text)
    summary_title: Mapped[str | None] = mapped_column(Text)


class Translation(Base):
    __tablename__ = "translations"
    __table_args__ = (UniqueConstraint("linear_id", "language", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    linear_id: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    reasons: Mapped[list | None] = mapped_column(JSONB)
    source_hash: Mapped[str] = mapped_column(Text, nullable=False)
    engine_version: Mapped[str] = mapped_column(Text, nullable=False)
    scores: Mapped[dict | None] = mapped_column(JSONB)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TranslationParagraph(Base):
    __tablename__ = "translation_paragraphs"
    __table_args__ = (UniqueConstraint("translation_id", "para_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    translation_id: Mapped[int] = mapped_column(ForeignKey("translations.id", ondelete="CASCADE"), nullable=False)
    para_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    source_hash: Mapped[str] = mapped_column(Text, nullable=False)
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    sarvam_text: Mapped[str | None] = mapped_column(Text)
    postedit_text: Mapped[str | None] = mapped_column(Text)
    final_text: Mapped[str] = mapped_column(Text, nullable=False)
    back_translation: Mapped[str | None] = mapped_column(Text)
    drift: Mapped[float | None] = mapped_column(Float)
    issues: Mapped[list | None] = mapped_column(JSONB)
    refined: Mapped[bool] = mapped_column(Boolean, default=False)
