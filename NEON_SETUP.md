# PixelPlay on Neon

## Connected services

- **Postgres:** the app uses `psycopg` with Neon's pooled `DATABASE_URL`. For local runs, `db.py` loads `.env.local`; on Streamlit Community Cloud, add the same `DATABASE_URL` under app secrets.
- **Object Storage:** clue images go to the private `uploads` bucket through `boto3`. Postgres stores each image's object key, and the app reads the image through the S3 endpoint. The app also reads `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_ENDPOINT_URL_S3`, and `AWS_REGION` from environment variables or Streamlit secrets.
- **Functions:** Neon deployed the generated `hello` function as a service smoke check. PixelPlay's Streamlit pages do not call this function.
- **Auth:** enabled on the Neon branch, but PixelPlay continues to use its existing admin password and private participant tickets. The app does not use Neon Auth.
- **Realtime:** enabled on the Neon branch. PixelPlay currently refreshes its live views with Streamlit fragments and does not use Neon's Realtime client.
- **AI Gateway:** enabled on the Neon branch, but PixelPlay has no AI feature. Neon reports that no models are available until AI Gateway credits are added; no credits or payment method were added.

## Run locally

```powershell
python -m pip install -r requirements.txt
streamlit run app.py
```

Keep `.env.local` private. It is ignored by Git. For Streamlit Community Cloud, set `DATABASE_URL`, the four `AWS_*` values above, and `ADMIN_PASSWORD` in the app's Secrets settings. Do not upload `.env.local` to GitHub.

Neon provides the database and backend services; the Streamlit app itself still needs to be deployed to a Streamlit host.
