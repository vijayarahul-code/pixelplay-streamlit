from __future__ import annotations

import csv
import base64
import hashlib
import hmac
import io
import json
import os
import secrets
import time
from datetime import datetime

import streamlit as st
from PIL import Image, ImageOps

import db

st.set_page_config(page_title="PixelPlay", page_icon="🟪", layout="centered", initial_sidebar_state="collapsed")
db.init_db()

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&display=swap');
.stApp { background:radial-gradient(ellipse at 50% -20%,#392453 0%,#181424 48%,#101019 100%); color:#f5f0ff; font-family:'Space Grotesk',sans-serif; }
.block-container { max-width:900px; padding-top:2rem; padding-bottom:4rem; }
h1,h2,h3 { color:#faf7ff !important; letter-spacing:-.03em; }
[data-testid="stMetric"] { background:#211d31; border:1px solid #403455; border-radius:16px; padding:14px 18px; }
.stButton>button,.stFormSubmitButton>button { border-radius:12px; min-height:44px; font-weight:700; border:1px solid #8f6cf4; background:#7450df; color:#fff; }
.stButton>button:hover { border-color:#c0aaff; background:#8b68f4; color:white; }
div[data-baseweb="input"] input,div[data-baseweb="textarea"] textarea { background:#211d31; }
.pixel-card { background:linear-gradient(135deg,#282039,#1d1a2b); border:1px solid #493a64; padding:1.2rem; border-radius:18px; margin:.6rem 0; }
.muted { color:#b8aecb; }
.badge { display:inline-block; padding:.35rem .7rem; border-radius:999px; background:#382d50; color:#cdb9ff; font-weight:700; font-size:.85rem; }
.timer { font-size:clamp(2.7rem,10vw,5rem); font-weight:700; line-height:1; color:#c4a8ff; text-align:center; text-shadow:0 0 28px #744be966; }
footer { visibility:hidden; }
</style>
""", unsafe_allow_html=True)


def get_secret(name: str, default: str = "") -> str:
    try:
        value = st.secrets.get(name, default)
        if value:
            return str(value)
    except Exception:
        pass
    return os.getenv(name, default)


def phase_for(event: dict, now: float) -> tuple[str, int]:
    if event["status"] == "lobby":
        return "lobby", 0
    if event["status"] == "ended" or event["phase_started_at"] is None:
        return "ended", 0
    elapsed = max(0.0, now - float(event["phase_started_at"]))
    clue, answer = int(event["clue_seconds"]), int(event["answer_seconds"])
    if elapsed < clue:
        return "clue", max(0, int(clue - elapsed + 0.999))
    if elapsed < clue + answer:
        return "answer", max(0, int(clue + answer - elapsed + 0.999))
    return "waiting_next", 0


@st.cache_data(ttl=3600, max_entries=100)
def load_clue_image(event_id: str, question_id: str, updated_at: float) -> bytes:
    question = db.get_question(event_id, question_id)
    return bytes(question["image_data"]) if question and question.get("image_data") else b""


def _recover_participant() -> None:
    if st.session_state.get("participant"):
        return
    code, ticket = st.query_params.get("event"), st.query_params.get("ticket")
    if not code or not ticket:
        return
    event = db.get_event_by_code(str(code))
    if event:
        token_hash = hashlib.sha256(str(ticket).encode()).hexdigest()
        player = db.get_participant_by_token(event["id"], token_hash)
        if player:
            st.session_state["participant"] = {
                "event_id": event["id"], "code": event["code"],
                "id": player["id"], "name": player["name"],
            }


def _join() -> None:
    code = str(st.session_state.get("join_code", "")).strip().upper()
    name = " ".join(str(st.session_state.get("join_name", "")).split())
    if not (3 <= len(code) <= 24 and 2 <= len(name) <= 40):
        st.session_state["join_error"] = "Enter an event code and a name between 2 and 40 characters."
        return
    ticket = secrets.token_urlsafe(32)
    player, error = db.join_event(code, name, hashlib.sha256(ticket.encode()).hexdigest())
    if error:
        st.session_state["join_error"] = error
        return
    event = db.get_event(player["event_id"])
    st.session_state["participant"] = {
        "event_id": event["id"], "code": event["code"],
        "id": player["id"], "name": player["name"],
    }
    st.query_params["event"] = event["code"]
    st.query_params["ticket"] = ticket
    st.session_state.pop("join_error", None)


def show_player() -> None:
    participant = st.session_state.get("participant")
    if not participant:
        st.markdown("<div class='pixel-card'><h3>Ready to play?</h3><p class='muted'>Enter the event code from your host and choose a display name.</p></div>", unsafe_allow_html=True)
        with st.form("join_form"):
            st.text_input("Event code", key="join_code", max_chars=24, placeholder="PIX-ABCD")
            st.text_input("Your name", key="join_name", max_chars=40, placeholder="Display name")
            st.form_submit_button("Join game", use_container_width=True, type="primary", on_click=_join)
        if st.session_state.get("join_error"):
            st.error(st.session_state["join_error"])
        return

    @st.fragment(run_every="1s")
    def live_player() -> None:
        current = st.session_state.get("participant")
        if not current:
            return
        snapshot = db.player_snapshot(current["event_id"], current["id"])
        if not snapshot:
            st.error("This participant session could not be found. Reopen your private join link.")
            return
        event = snapshot["event"]
        phase, remaining = phase_for(event, time.time())
        question_count = snapshot["total_questions"]
        st.markdown(f"<span class='badge'>PLAYER · {current['name']}</span>", unsafe_allow_html=True)
        st.markdown(f"<p class='muted' style='text-align:center'>Event {event['code']} · {question_count} questions</p>", unsafe_allow_html=True)

        if event["status"] == "lobby":
            st.markdown("<div class='pixel-card'><h2>You're in!</h2><p class='muted'>The host will start the game soon. Keep this page open.</p></div>", unsafe_allow_html=True)
            st.caption("Your private participant link can restore your session after a refresh. Keep it to yourself.")
            return
        if phase == "ended":
            st.markdown("<div class='pixel-card'><h2>Thanks for playing!</h2><p class='muted'>The game has ended. Your host will take it from here.</p></div>", unsafe_allow_html=True)
            return
        if not question_count:
            st.info("Waiting for the host to prepare the questions.")
            return

        question = snapshot["question"]
        if not question:
            st.info("Waiting for the host to continue.")
            return
        index = int(event["current_question_index"])
        saved = snapshot["answer"]
        st.markdown(f"<p class='muted' style='text-align:center'>QUESTION {index + 1} OF {question_count}</p>", unsafe_allow_html=True)
        st.subheader(question["prompt"])

        if phase == "clue":
            image = load_clue_image(event["id"], question["id"], float(question["updated_at"]))
            if image:
                st.image(image, use_container_width=True)
            st.markdown(f"<div class='timer'>{remaining}</div><p class='muted' style='text-align:center'>CLUE IMAGE · answer opens when the timer ends</p>", unsafe_allow_html=True)
        elif phase == "answer":
            st.markdown(f"<div class='timer'>{remaining}</div><p class='muted' style='text-align:center'>ANSWER TIME · clue image hidden</p>", unsafe_allow_html=True)
            if saved and saved["is_final"]:
                st.success("Answer submitted. Waiting for the host.")
            else:
                key = f"answer_{current['id']}_{question['id']}"
                if key not in st.session_state:
                    st.session_state[key] = saved["answer_text"] if saved else ""
                st.text_input("Your answer", key=key, max_chars=200, placeholder="Type your answer")
                left, right = st.columns(2)
                with left:
                    if st.button("Submit answer", key=f"submit_{question['id']}", use_container_width=True, type="primary"):
                        latest = db.get_event(event["id"])
                        latest_phase = phase_for(latest, time.time())[0] if latest else "ended"
                        if latest_phase == "answer":
                            db.save_answer(event["id"], question["id"], current["id"], st.session_state.get(key, ""), final=True)
                            st.rerun(scope="fragment")
                        else:
                            st.warning("Answer time is over. Your answer will be saved automatically.")
                with right:
                    st.caption("Other players cannot see your answer.")
        elif phase == "waiting_next":
            if not saved or not saved["is_final"]:
                key = f"answer_{current['id']}_{question['id']}"
                draft = st.session_state.get(key, saved["answer_text"] if saved else "")
                db.save_answer(event["id"], question["id"], current["id"], draft, auto=True, final=True)
            st.markdown("<div class='pixel-card'><h3>Time's up!</h3><p class='muted'>Your answer has been saved. Waiting for the host to continue.</p></div>", unsafe_allow_html=True)

    live_player()


def admin_password_gate() -> bool:
    password = get_secret("ADMIN_PASSWORD")
    if not password:
        st.warning("Admin login is disabled. Add ADMIN_PASSWORD to local environment or Streamlit secrets.")
        return False
    if st.session_state.get("admin_authenticated"):
        return True
    with st.form("admin_login"):
        entered = st.text_input("Admin password", type="password")
        submitted = st.form_submit_button("Sign in", use_container_width=True, type="primary")
    if submitted:
        if hmac.compare_digest(entered, password):
            st.session_state["admin_authenticated"] = True
            st.rerun()
        st.error("That password did not match.")
    return False


def new_event_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "PIX-" + "".join(secrets.choice(alphabet) for _ in range(4))


def optimize_image(upload) -> bytes:
    raw = upload.getvalue()
    if not raw or len(raw) > 10 * 1024 * 1024:
        raise ValueError("Choose an image smaller than 10 MB.")
    try:
        original = Image.open(io.BytesIO(raw))
        original.verify()
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    except Exception as exc:
        raise ValueError("That file is not a supported image.") from exc
    image.thumbnail((1280, 960), Image.Resampling.LANCZOS)
    result = io.BytesIO()
    image.save(result, format="WEBP", quality=82, method=5)
    return result.getvalue()


def show_question_editor(event_id: str, questions: list[dict]) -> None:
    st.markdown("#### Questions")
    with st.expander("＋ Add question", expanded=not bool(questions)):
        with st.form("add_question", clear_on_submit=True):
            prompt = st.text_input("Question prompt", max_chars=200)
            answer = st.text_input("Correct answer", max_chars=200)
            image = st.file_uploader("Clue image", type=["png", "jpg", "jpeg", "webp"], help="Images are optimized and stored with the event data.")
            add = st.form_submit_button("Add question", type="primary")
        if add:
            if not prompt.strip() or not answer.strip() or not image:
                st.error("Enter the prompt and correct answer, then upload a clue image.")
            else:
                try:
                    db.create_question(event_id, prompt.strip(), answer.strip(), optimize_image(image), "image/webp")
                    st.success("Question added.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

    questions = db.list_questions(event_id)
    for i, question in enumerate(questions):
        with st.container(border=True):
            a, b, c = st.columns([7, 1, 1])
            a.markdown(f"**{i + 1}. {question['prompt']}**  \nAnswer key (admin only): ||{question['correct_answer']}||")
            b.button("↑", key=f"up_{question['id']}", disabled=i == 0, on_click=db.move_question, args=(event_id, question["id"], -1))
            c.button("↓", key=f"down_{question['id']}", disabled=i == len(questions) - 1, on_click=db.move_question, args=(event_id, question["id"], 1))
            with st.expander("Edit or remove"):
                with st.form(f"edit_{question['id']}"):
                    prompt_edit = st.text_input("Prompt", value=question["prompt"], key=f"prompt_{question['id']}")
                    answer_edit = st.text_input("Answer key", value=question["correct_answer"], key=f"key_{question['id']}")
                    replacement = st.file_uploader("Replace image (optional)", type=["png", "jpg", "jpeg", "webp"], key=f"image_{question['id']}")
                    update = st.form_submit_button("Save changes")
                if update and prompt_edit.strip() and answer_edit.strip():
                    try:
                        image_data = optimize_image(replacement) if replacement else None
                        db.update_question(question["id"], prompt_edit.strip(), answer_edit.strip(), image_data, "image/webp" if image_data else None, event_id)
                        st.rerun()
                    except ValueError as exc:
                        st.error(str(exc))
                if st.button("Delete question", key=f"delete_{question['id']}"):
                    db.delete_question(event_id, question["id"])
                    st.rerun()


def show_live_admin(event_id: str) -> None:
    @st.fragment(run_every="2s")
    def live_controls() -> None:
        snapshot = db.admin_snapshot(event_id)
        if not snapshot:
            st.warning("Event not found.")
            return
        event = snapshot["event"]
        questions = snapshot["questions"]
        participants = snapshot["participants"]
        phase, remaining = phase_for(event, time.time())
        st.markdown(f"<div class='pixel-card'><h2>{event['title']}</h2><p class='muted'>Share this event code</p><div style='font-size:2rem;font-weight:700;letter-spacing:.16em;color:#c4a8ff'>{event['code']}</div></div>", unsafe_allow_html=True)
        x, y, z = st.columns(3)
        x.metric("Participants", f"{len(participants)} / {event['max_participants']}")
        y.metric("Questions", len(questions))
        z.metric("Event", event["status"].title())
        st.progress(min(1.0, len(participants) / max(1, int(event["max_participants"]))), text="Lobby capacity")

        if event["status"] == "lobby":
            if st.button("Start game", type="primary", disabled=not questions, use_container_width=True, key="start_game"):
                db.update_event(event_id, "active", 0, time.time())
                st.rerun(scope="fragment")
            if not questions:
                st.caption("Add at least one question before starting.")
        elif event["status"] == "active":
            if phase == "waiting_next" and int(event["current_question_index"]) < len(questions) - 1:
                if st.button("Next question", type="primary", use_container_width=True, key=f"next_{event['current_question_index']}"):
                    db.update_event(event_id, "active", int(event["current_question_index"]) + 1, time.time())
                    st.rerun(scope="fragment")
            elif phase == "waiting_next":
                if st.button("Finish event", type="primary", use_container_width=True, key="finish_event"):
                    db.update_event(event_id, "ended", int(event["current_question_index"]), event["phase_started_at"])
                    st.rerun(scope="fragment")
            else:
                idx = min(int(event["current_question_index"]), max(0, len(questions) - 1))
                label = f"Question {idx + 1} · {phase.replace('_', ' ').title()}"
                st.markdown(f"<div class='pixel-card'><h3>{label}</h3><div class='timer'>{remaining}</div></div>", unsafe_allow_html=True)
            if st.button("End game now", key="end_game", use_container_width=True):
                db.update_event(event_id, "ended", int(event["current_question_index"]), event["phase_started_at"])
                st.rerun(scope="fragment")
        else:
            st.success("Event ended. Participants see a neutral completion message.")

        st.markdown("#### Participants")
        if participants:
            st.dataframe(
                [{"Name": p["name"], "Answers saved": p["answered_count"], "Joined": datetime.fromtimestamp(p["joined_at"]).strftime("%H:%M:%S")} for p in participants],
                use_container_width=True, hide_index=True,
            )
        else:
            st.info("No participants have joined yet.")
        st.caption(f"Live refresh · {datetime.now().strftime('%H:%M:%S')}")
    live_controls()


def show_admin() -> None:
    if not admin_password_gate():
        return
    if not db.uses_postgres():
        st.warning("Local SQLite mode is active. This is for practice only; use DATABASE_URL in Streamlit secrets before running the real event so records survive restarts.")
    top, action = st.columns([5, 1])
    top.subheader("Host control room")
    if action.button("Sign out"):
        st.session_state["admin_authenticated"] = False
        st.rerun()

    events = db.list_events()
    with st.expander("＋ Create an event", expanded=not bool(events)):
        with st.form("create_event"):
            title = st.text_input("Event name", max_chars=80, placeholder="PixelPlay Visual Quiz")
            cap = st.number_input("Participant limit", min_value=1, max_value=40, value=40)
            create = st.form_submit_button("Create event", type="primary")
        if create:
            if not title.strip():
                st.error("Add an event name.")
            else:
                try:
                    event = db.create_event(title.strip(), new_event_code(), int(cap))
                    st.session_state["selected_event"] = event["id"]
                    st.rerun()
                except Exception as exc:
                    st.error(f"Could not create the event: {exc}")
    events = db.list_events()
    if not events:
        st.info("Create your first event, then add questions and clue images.")
        return

    event_ids = [e["id"] for e in events]
    selected = st.session_state.get("selected_event")
    selected_index = event_ids.index(selected) if selected in event_ids else 0
    event_id = st.selectbox(
        "Choose event", event_ids, index=selected_index,
        format_func=lambda value: next(f"{e['title']} · {e['code']} · {e['status']}" for e in events if e["id"] == value),
    )
    st.session_state["selected_event"] = event_id
    event = db.get_event(event_id)
    questions = db.list_questions(event_id)
    if event["status"] == "lobby":
        show_question_editor(event_id, questions)
    show_live_admin(event_id)

    event = db.get_event(event_id)
    if event and event["status"] == "ended":
        snapshot = db.admin_snapshot(event_id)
        answers = snapshot["answers"]
        st.markdown("#### Answers · admin only")
        if answers:
            rows = []
            for item in answers:
                actual = " ".join(item["answer_text"].casefold().split())
                expected = " ".join(item["correct_answer"].casefold().split())
                rows.append({
                    "Participant": item["participant_name"], "Question": item["prompt"],
                    "Answer": item["answer_text"], "Correct": bool(actual and actual == expected),
                    "Auto-submitted": bool(item["auto_submitted"]),
                })
            st.dataframe(rows, use_container_width=True, hide_index=True)
        else:
            st.info("No answers were submitted.")
        output = io.StringIO()
        fields = ["participant_name", "prompt", "answer_text", "correct_answer", "auto_submitted", "submitted_at"]
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows([{key: item[key] for key in fields} for item in answers])
        st.download_button("Download answers CSV", output.getvalue().encode("utf-8-sig"), file_name=f"pixelplay-{event['code']}-answers.csv", mime="text/csv")
        image_questions = db.list_questions(event_id, include_images=True)
        for question in image_questions:
            question["image_data"] = base64.b64encode(bytes(question["image_data"])).decode("ascii")
        backup_participants = [
            {key: value for key, value in player.items() if key not in {"token_hash", "normalized_name"}}
            for player in snapshot["participants"]
        ]
        backup = {
            "event": event, "questions": image_questions,
            "participants": backup_participants, "answers": answers,
        }
        st.download_button("Download JSON backup", json.dumps(backup, default=str, ensure_ascii=False, indent=2).encode(), file_name=f"pixelplay-{event['code']}-backup.json", mime="application/json")


_recover_participant()
st.markdown("<div style='text-align:center;font-size:3rem;margin-bottom:-.8rem'>🟪🟦🟪</div>", unsafe_allow_html=True)
st.title("PixelPlay")
st.caption("A live visual quiz for curious minds.")

with st.sidebar:
    st.markdown("### 🟪 PixelPlay")
    page = st.radio("Open", ["Join a game", "Host admin"], label_visibility="collapsed")

if page == "Join a game":
    show_player()
else:
    show_admin()
