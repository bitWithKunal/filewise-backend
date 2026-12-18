# Filewise backend

API server for [Filewise](https://github.com/bitWithKunal/filewise), the file converter: 59 tools (PDF, Office,
image, audio, video), accounts, history and plans. Flask, PyMuPDF, LibreOffice, Ghostscript, FFmpeg, faster-whisper.

This repo holds only the backend so it can be deployed on its own. The pages live in the main repo.

## Deploy on Render

New → Web Service → Public Git Repository → this repo's URL. Render builds the `Dockerfile` (it installs
LibreOffice, Ghostscript and FFmpeg). Or New → Blueprint, which reads `render.yaml`.

Set `CONVERTER_SECRET_KEY` to a long random value so logins survive restarts. Health check: `/api/health`.

Free plan: sleeps after 15 minutes idle, 512 MB RAM, and the database (accounts, history) is lost on every restart.
Keep it with a paid plan and a persistent disk mounted at `/app/data`.

## Connect the pages

Serve the pages from the same address as the API, so the login cookie works. On Netlify, add `netlify.toml` to the
main repo:

```toml
[[redirects]]
  from = "/api/*"
  to = "https://YOUR-SERVICE.onrender.com/api/:splat"
  status = 200
  force = true
```

## Run locally

```
python -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
.venv/bin/python run.py          # http://127.0.0.1:5050/api/health
```

Settings: see `.env.example`.
