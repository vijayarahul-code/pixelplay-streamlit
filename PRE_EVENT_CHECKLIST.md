# PixelPlay Streamlit event checklist

- [ ] Confirm the hosted app opens and the admin password works.
- [ ] Confirm the app is connected to PostgreSQL, not the local SQLite fallback.
- [ ] Create the event and check the 40-player limit.
- [ ] Add all questions, correct answers, and clue images; verify order and previews.
- [ ] Join using a participant phone and a second browser/device.
- [ ] Rehearse the 15-second clue phase, 15-second answer phase, auto-submit, and host-controlled Next Question.
- [ ] Confirm refresh does not reset the timer and participants cannot see keys, correctness, scores, or a leaderboard.
- [ ] Keep the host dashboard open before participants arrive; a sleeping free database or app may need time to wake.
- [ ] Share only the public app URL and event code. Each participant's reconnect URL contains a private ticket.
- [ ] After the event, end it and download the answers CSV and JSON backup, including clue images.
- [ ] Keep the exported backups somewhere private.
