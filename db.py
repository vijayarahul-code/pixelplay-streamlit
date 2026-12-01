"""PixelPlay shared database layer. SQLite locally; PostgreSQL on hosted deployments."""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import streamlit as st
from dotenv import load_dotenv
from botocore.config import Config as S3Config

# Neon CLI writes local service variables to .env.local. Load the file for
# local Streamlit runs; deployed hosts should set the same variables directly.
_PROJECT_DIR = Path(__file__).resolve().parent
load_dotenv(_PROJECT_DIR / ".env.local")
load_dotenv(_PROJECT_DIR / ".env")

DB_PATH = Path(os.getenv("PIXELPLAY_DB_PATH", Path(__file__).parent / "data" / "pixelplay.sqlite"))


def _database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        return url
    try:
        return str(st.secrets.get("DATABASE_URL", "")).strip()
    except Exception:
        return ""


@st.cache_resource
def _pool(url: str):
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    return ConnectionPool(
        conninfo=url, min_size=1, max_size=20,
        kwargs={"row_factory": dict_row}, open=True, timeout=15,
    )


def _object_storage_enabled() -> bool:
    return all(_setting(name) for name in (
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_ENDPOINT_URL_S3", "AWS_REGION",
    ))


def _setting(name: str, default: str = "") -> str:
    value = os.getenv(name, "").strip()
    if value:
        return value
    try:
        return str(st.secrets.get(name, default)).strip()
    except Exception:
        return default


def _s3_credentials() -> tuple[str, str, str, str]:
    return (
        _setting("AWS_ENDPOINT_URL_S3"), _setting("AWS_REGION"),
        _setting("AWS_ACCESS_KEY_ID"), _setting("AWS_SECRET_ACCESS_KEY"),
    )


@st.cache_resource
def _s3_client(endpoint: str, region: str, access_key: str, secret_key: str):
    import boto3
    return boto3.client(
        "s3", endpoint_url=endpoint, region_name=region,
        aws_access_key_id=access_key, aws_secret_access_key=secret_key,
        config=S3Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3, "mode": "standard"}),
    )


def _image_bucket() -> str:
    return _setting("PIXELPLAY_IMAGE_BUCKET", "uploads") or "uploads"


def _upload_image(key: str, image: bytes, mime: str) -> None:
    client = _s3_client(*_s3_credentials())
    client.put_object(Bucket=_image_bucket(), Key=key, Body=image, ContentType=mime)


def _download_image(key: str) -> bytes:
    client = _s3_client(*_s3_credentials())
    response = client.get_object(Bucket=_image_bucket(), Key=key)
    with response["Body"] as body:
        return body.read()


def _delete_image(key: str | None) -> None:
    if not key or not _object_storage_enabled():
        return
    client = _s3_client(*_s3_credentials())
    client.delete_object(Bucket=_image_bucket(), Key=key)


@contextmanager
def _connection() -> Iterator[Any]:
    url = _database_url()
    if url:
        with _pool(url).connection() as conn:
            yield conn
    else:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _sql(statement: str) -> str:
    return statement.replace("?", "%s") if _database_url() else statement


def uses_postgres() -> bool:
    return bool(_database_url())


def _one(statement: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    with _connection() as conn:
        row = conn.execute(_sql(statement), params).fetchone()
        return dict(row) if row is not None else None


def _all(statement: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with _connection() as conn:
        return [dict(row) for row in conn.execute(_sql(statement), params).fetchall()]


def _execute(statement: str, params: tuple[Any, ...] = ()) -> None:
    with _connection() as conn:
        conn.execute(_sql(statement), params)


def init_db() -> None:
    image_type = "BYTEA" if _database_url() else "BLOB"
    statements = [
        """CREATE TABLE IF NOT EXISTS events (
            id TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'lobby', current_question_index INTEGER NOT NULL DEFAULT 0,
            phase_started_at DOUBLE PRECISION, clue_seconds INTEGER NOT NULL DEFAULT 15,
            answer_seconds INTEGER NOT NULL DEFAULT 15, max_participants INTEGER NOT NULL DEFAULT 40,
            created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL)""",
        f"""CREATE TABLE IF NOT EXISTS questions (
            id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            position INTEGER NOT NULL, prompt TEXT NOT NULL, correct_answer TEXT NOT NULL,
            image_data {image_type}, image_object_key TEXT, image_mime TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL, updated_at DOUBLE PRECISION NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS participants (
            id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            name TEXT NOT NULL, normalized_name TEXT NOT NULL, token_hash TEXT NOT NULL,
            joined_at DOUBLE PRECISION NOT NULL, last_seen_at DOUBLE PRECISION NOT NULL,
            UNIQUE(event_id, normalized_name), UNIQUE(event_id, token_hash))""",
        """CREATE TABLE IF NOT EXISTS answers (
            id TEXT PRIMARY KEY, event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            question_id TEXT NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
            participant_id TEXT NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
            answer_text TEXT NOT NULL DEFAULT '', submitted_at DOUBLE PRECISION NOT NULL,
            auto_submitted INTEGER NOT NULL DEFAULT 0, is_final INTEGER NOT NULL DEFAULT 0,
            UNIQUE(event_id, question_id, participant_id))""",
        "CREATE INDEX IF NOT EXISTS idx_questions_event_position ON questions(event_id, position)",
        "CREATE INDEX IF NOT EXISTS idx_participants_event ON participants(event_id)",
        "CREATE INDEX IF NOT EXISTS idx_answers_event_question ON answers(event_id, question_id)",
    ]
    with _connection() as conn:
        for statement in statements:
            conn.execute(statement)
        if _database_url():
            conn.execute("ALTER TABLE questions ADD COLUMN IF NOT EXISTS image_object_key TEXT")
            conn.execute("ALTER TABLE questions ALTER COLUMN image_data DROP NOT NULL")
        else:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(questions)").fetchall()}
            if "image_object_key" not in columns:
                conn.execute("ALTER TABLE questions ADD COLUMN image_object_key TEXT")


def create_event(title: str, code: str, max_participants: int = 40) -> dict[str, Any]:
    now, event_id = time.time(), uuid.uuid4().hex
    _execute(
        """INSERT INTO events (id, code, title, status, max_participants, created_at, updated_at)
           VALUES (?, ?, ?, 'lobby', ?, ?, ?)""",
        (event_id, code, title, max_participants, now, now),
    )
    return get_event(event_id)


def list_events() -> list[dict[str, Any]]:
    return _all("SELECT * FROM events ORDER BY created_at DESC")


def get_event(event_id: str) -> dict[str, Any] | None:
    return _one("SELECT * FROM events WHERE id = ?", (event_id,))


def get_event_by_code(code: str) -> dict[str, Any] | None:
    return _one("SELECT * FROM events WHERE code = ?", (code.strip().upper(),))


def list_questions(event_id: str, include_images: bool = False) -> list[dict[str, Any]]:
    columns = "*" if include_images else "id, event_id, position, prompt, correct_answer, image_object_key, image_mime, created_at, updated_at"
    rows = _all(f"SELECT {columns} FROM questions WHERE event_id = ? ORDER BY position, created_at", (event_id,))
    if include_images:
        for row in rows:
            if row.get("image_object_key"):
                row["image_data"] = _download_image(row["image_object_key"])
    return rows


def get_question(event_id: str, question_id: str) -> dict[str, Any] | None:
    return _one("SELECT * FROM questions WHERE event_id = ? AND id = ?", (event_id, question_id))


def get_question_image(event_id: str, question_id: str) -> bytes:
    row = _one(
        "SELECT image_data, image_object_key FROM questions WHERE event_id = ? AND id = ?",
        (event_id, question_id),
    )
    if not row:
        return b""
    if row.get("image_object_key"):
        return _download_image(row["image_object_key"])
    return bytes(row["image_data"]) if row.get("image_data") else b""


def create_question(event_id: str, prompt: str, answer: str, image: bytes, mime: str) -> None:
    now, question_id = time.time(), uuid.uuid4().hex
    image_key = f"clues/{event_id}/{question_id}" if _database_url() and _object_storage_enabled() else None
    if image_key:
        _upload_image(image_key, image, mime)
    try:
        _execute(
            """INSERT INTO questions (id, event_id, position, prompt, correct_answer, image_data, image_object_key, image_mime, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (question_id, event_id, len(list_questions(event_id)), prompt, answer, None if image_key else image, image_key, mime, now, now),
        )
    except Exception:
        _delete_image(image_key)
        raise


def update_question(question_id: str, prompt: str, answer: str, image: bytes | None, mime: str | None, event_id: str) -> None:
    now = time.time()
    old = get_question(event_id, question_id)
    if image is None:
        _execute(
            "UPDATE questions SET prompt = ?, correct_answer = ?, updated_at = ? WHERE id = ? AND event_id = ?",
            (prompt, answer, now, question_id, event_id),
        )
    else:
        image_key = f"clues/{event_id}/{uuid.uuid4().hex}" if _database_url() and _object_storage_enabled() else None
        if image_key:
            _upload_image(image_key, image, mime or "image/webp")
        try:
            _execute(
                "UPDATE questions SET prompt = ?, correct_answer = ?, image_data = ?, image_object_key = ?, image_mime = ?, updated_at = ? WHERE id = ? AND event_id = ?",
                (prompt, answer, None if image_key else image, image_key, mime or "image/webp", now, question_id, event_id),
            )
        except Exception:
            _delete_image(image_key)
            raise
        if old:
            _delete_image(old.get("image_object_key"))


def delete_question(event_id: str, question_id: str) -> None:
    old = get_question(event_id, question_id)
    _execute("DELETE FROM questions WHERE event_id = ? AND id = ?", (event_id, question_id))
    if old:
        _delete_image(old.get("image_object_key"))
    with _connection() as conn:
        for position, row in enumerate(list_questions(event_id)):
            conn.execute(_sql("UPDATE questions SET position = ? WHERE id = ?"), (position, row["id"]))


def move_question(event_id: str, question_id: str, direction: int) -> None:
    rows = list_questions(event_id)
    index = next((i for i, row in enumerate(rows) if row["id"] == question_id), -1)
    other = index + direction
    if index < 0 or not 0 <= other < len(rows):
        return
    now = time.time()
    with _connection() as conn:
        conn.execute(_sql("UPDATE questions SET position = ?, updated_at = ? WHERE id = ?"), (other, now, rows[index]["id"]))
        conn.execute(_sql("UPDATE questions SET position = ?, updated_at = ? WHERE id = ?"), (index, now, rows[other]["id"]))


def join_event(code: str, name: str, token_hash: str) -> tuple[dict[str, Any] | None, str | None]:
    normalized, now = " ".join(name.casefold().split()), time.time()
    with _connection() as conn:
        if _database_url():
            event = conn.execute(_sql("SELECT * FROM events WHERE code = ? FOR UPDATE"), (code,)).fetchone()
        else:
            conn.execute("BEGIN IMMEDIATE")
            event = conn.execute("SELECT * FROM events WHERE code = ?", (code,)).fetchone()
        event = dict(event) if event is not None else None
        if not event:
            return None, "Event code not found."
        if event["status"] == "ended":
            return None, "This event has already ended."
        existing = conn.execute(
            _sql("SELECT * FROM participants WHERE event_id = ? AND token_hash = ?"),
            (event["id"], token_hash),
        ).fetchone()
        if existing:
            existing = dict(existing)
            conn.execute(_sql("UPDATE participants SET last_seen_at = ? WHERE id = ?"), (now, existing["id"]))
            return existing, None
        duplicate = conn.execute(
            _sql("SELECT id FROM participants WHERE event_id = ? AND normalized_name = ?"),
            (event["id"], normalized),
        ).fetchone()
        if duplicate:
            return None, "That name is already used. Open your original private participant link to resume."
        count = conn.execute(_sql("SELECT COUNT(*) AS n FROM participants WHERE event_id = ?"), (event["id"],)).fetchone()
        if int(count["n"]) >= int(event["max_participants"]):
            return None, "This event has reached its participant limit."
        participant_id = uuid.uuid4().hex
        conn.execute(
            _sql("""INSERT INTO participants (id, event_id, name, normalized_name, token_hash, joined_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)"""),
            (participant_id, event["id"], name.strip(), normalized, token_hash, now, now),
        )
        row = conn.execute(_sql("SELECT * FROM participants WHERE id = ?"), (participant_id,)).fetchone()
        return dict(row), None


def get_participant_by_token(event_id: str, token_hash: str) -> dict[str, Any] | None:
    return _one("SELECT * FROM participants WHERE event_id = ? AND token_hash = ?", (event_id, token_hash))


def get_participant_by_id(participant_id: str) -> dict[str, Any] | None:
    return _one("SELECT * FROM participants WHERE id = ?", (participant_id,))


def player_snapshot(event_id: str, participant_id: str) -> dict[str, Any] | None:
    row = _one(
        """SELECT e.*,
                  p.id AS player_id,
                  (SELECT COUNT(*) FROM participants pc WHERE pc.event_id = e.id) AS participant_count,
                  (SELECT COUNT(*) FROM questions qc WHERE qc.event_id = e.id) AS total_questions,
                  q.id AS current_question_id, q.prompt AS current_prompt,
                  q.updated_at AS question_updated_at,
                  a.id AS answer_id, a.answer_text, a.is_final, a.auto_submitted
           FROM events e
           JOIN participants p ON p.event_id = e.id AND p.id = ?
           LEFT JOIN questions q ON q.event_id = e.id AND q.position = e.current_question_index
           LEFT JOIN answers a ON a.event_id = e.id AND a.question_id = q.id AND a.participant_id = p.id
           WHERE e.id = ?""",
        (participant_id, event_id),
    )
    if not row:
        return None
    event = {key: row[key] for key in (
        "id", "code", "title", "status", "current_question_index", "phase_started_at",
        "clue_seconds", "answer_seconds", "max_participants", "created_at", "updated_at",
    )}
    question = None
    if row["current_question_id"]:
        question = {
            "id": row["current_question_id"], "prompt": row["current_prompt"],
            "updated_at": row["question_updated_at"],
        }
    answer = None
    if row["answer_id"]:
        answer = {
            "id": row["answer_id"], "answer_text": row["answer_text"],
            "is_final": row["is_final"], "auto_submitted": row["auto_submitted"],
        }
    return {
        "event": event, "question": question, "answer": answer,
        "participant_count": int(row["participant_count"]),
        "total_questions": int(row["total_questions"]),
    }


def list_participants(event_id: str) -> list[dict[str, Any]]:
    return _all("SELECT * FROM participants WHERE event_id = ? ORDER BY joined_at", (event_id,))


def get_answer(event_id: str, question_id: str, participant_id: str) -> dict[str, Any] | None:
    return _one("SELECT * FROM answers WHERE event_id = ? AND question_id = ? AND participant_id = ?", (event_id, question_id, participant_id))


def save_answer(event_id: str, question_id: str, participant_id: str, answer: str, auto: bool = False, final: bool = False) -> None:
    _execute(
        """INSERT INTO answers (id, event_id, question_id, participant_id, answer_text, submitted_at, auto_submitted, is_final)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(event_id, question_id, participant_id) DO UPDATE SET
             answer_text = excluded.answer_text, submitted_at = excluded.submitted_at,
             auto_submitted = excluded.auto_submitted, is_final = excluded.is_final
           WHERE answers.is_final = 0""",
        (uuid.uuid4().hex, event_id, question_id, participant_id, answer[:200], time.time(), int(auto), int(final)),
    )


def list_answers(event_id: str) -> list[dict[str, Any]]:
    return _all(
        """SELECT a.*, p.name AS participant_name, q.prompt, q.correct_answer
           FROM answers a JOIN participants p ON p.id = a.participant_id
           JOIN questions q ON q.id = a.question_id
           WHERE a.event_id = ? ORDER BY p.joined_at, q.position""",
        (event_id,),
    )


def update_event(event_id: str, status: str, index: int, started_at: float | None) -> None:
    _execute(
        "UPDATE events SET status = ?, current_question_index = ?, phase_started_at = ?, updated_at = ? WHERE id = ?",
        (status, index, started_at, time.time(), event_id),
    )


def admin_snapshot(event_id: str) -> dict[str, Any]:
    event = get_event(event_id)
    if not event:
        return {}
    questions, participants, answers = list_questions(event_id), list_participants(event_id), list_answers(event_id)
    counts: dict[str, int] = {}
    for answer in answers:
        counts[answer["participant_id"]] = counts.get(answer["participant_id"], 0) + 1
    for participant in participants:
        participant["answered_count"] = counts.get(participant["id"], 0)
    return {"event": event, "questions": questions, "participants": participants, "answers": answers}
