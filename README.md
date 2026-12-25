# 🏢 SocietyByLaw v1.0

**All-in-one Housing Society Management + AI ByeLaw Assistant for India.**
Built for compliance with the **Maharashtra Co-operative Societies Act, 1960**
and the **Model Co-operative Housing Society Bye-laws, 2014** (Bye-laws 66-71:
maintenance, funds, and recovery of dues).

Open source · 100% free-tier deployable (Render.com + Supabase + Hugging Face) · $0/month.

---

## ✨ Modules

| # | Module | Highlights |
|---|--------|-----------|
| 1 | **Maintenance Tracker** | Monthly/Quarterly billing, area-wise slab rates (flat vs shop), a fully data-driven **Custom Breakage Rule Engine** (sinking fund, repair fund, parking, festival fund, etc.), automatic arrears carry-forward, 2% late fee after the 5th — Bye-law 66-71 compliant |
| 2 | **Bill Generation** | Auto PDF bill with society logo + UPI QR code, email-to-owner, paid/unpaid tracking, defaulter report, distinct rates for shops vs flats |
| 3 | **Grievance Portal** | Member ticketing with photo upload, status workflow (Open → In Progress → Resolved), **automatic escalation after 7 days**, CSV export for AGM records |
| 4 | **Admin Panel** | Dashboard (Total Collection, Total Due, Open Tickets), Role-based access (Admin / Committee / Member) |
| 5 | **ByeLaw AI Chatbot** | RAG chatbot over `Model_Byelaws_2014.pdf` using FAISS + multilingual embeddings + Llama-3.1-8B-Instruct. Answers in **English / Hindi / Marathi** and cites the **Bye-law number + PDF page**. Also generates **AGM Notice**, **NOC**, and **Defaulter Letter** PDFs. |

---

## 🧱 Tech Stack (100% free & open source)

- **Backend:** Python 3.10, Flask, Flask-Login, Flask-SQLAlchemy, Flask-Migrate
- **Database:** PostgreSQL via [Supabase](https://supabase.com) free tier — `migrations/schema.sql`
- **Frontend:** HTML5 + Jinja2 + TailwindCSS (CDN) + Alpine.js — mobile-first, no build step
- **AI / RAG:** langchain, faiss-cpu, sentence-transformers, transformers, huggingface-hub
- **PDF / QR:** reportlab, qrcode, PyPDF2
- **Deploy:** gunicorn, python-dotenv, `Procfile`

---

## 📁 Folder Structure

```
societybylaw/
├── app/
│   ├── __init__.py            # App factory
│   ├── config.py               # Env-driven config
│   ├── extensions.py           # db, login_manager, migrate, mail
│   ├── models.py                # All SQLAlchemy models
│   ├── cli.py                   # flask seed-admin / seed-demo / build-byelaw-index
│   ├── utils.py                  # @admin_required / @committee_required decorators
│   ├── auth/                     # Login / Register
│   ├── maintenance/              # Slab + Breakage Rule Engine (Module 1)
│   ├── billing/                  # PDF bill + QR + email + defaulters (Module 2)
│   ├── grievance/                 # Ticketing + escalation + AGM export (Module 3)
│   ├── admin/                     # Dashboard, flats, users (Module 4)
│   ├── chatbot/                    # RAG + doc generator (Module 5)
│   │   ├── ingest.py                # PDF → FAISS index builder
│   │   ├── rag.py                    # Retrieval + LLM answer pipeline
│   │   └── doc_gen.py                 # AGM Notice / NOC / Defaulter Letter PDFs
│   ├── templates/                      # Jinja2 + Tailwind + Alpine, per module
│   └── static/                          # uploads/, css/, js/, img/logo.png
├── migrations/
│   └── schema.sql                # Raw SQL schema (Supabase SQL editor friendly)
├── scripts/
│   ├── local_setup.sh             # venv + install + migrate + seed demo data
│   └── setup_byelaw_index.sh       # copy PDF + build FAISS index
├── data/
│   ├── byelaws/Model_Byelaws_2014.pdf   # ← you supply this (not redistributed)
│   └── faiss_index_local/                # generated vector store
├── requirements.txt
├── Procfile
├── .env.example
├── run.py
└── README.md
```

---

## 🚀 Quick Start (local)

```bash
git clone <your-fork-url> societybylaw && cd societybylaw
cp .env.example .env          # edit values (DB URL, mail, HF token, society info)
bash scripts/local_setup.sh   # venv, pip install, db migrate, seed demo data
source .venv/bin/activate
flask run
```

Demo logins (from `flask seed-demo`):
- **Admin:** `admin@societybylaw.example.com` / `Admin@123`
- **Member:** `member@societybylaw.example.com` / `Member@123`

### Enable the AI Chatbot

1. Get a **free** Hugging Face token → https://huggingface.co/settings/tokens, add it as
   `HUGGINGFACEHUB_API_TOKEN` in `.env`.
2. Request access to `meta-llama/Meta-Llama-3.1-8B-Instruct` on Hugging Face (free, instant for
   most accounts), or swap `LLM_REPO_ID` for any other free instruct model you have access to.
3. Place your official `Model_Byelaws_2014.pdf` at `data/byelaws/Model_Byelaws_2014.pdf`
   (or run `scripts/setup_byelaw_index.sh /path/to/file.pdf`).
4. Build the vector index: `flask build-byelaw-index`.

> **Why not run Llama-3.1-8B locally in 4-bit as literally specified?** Render's free tier is
> CPU-only with 512 MB RAM — nowhere near enough for an 8B model even quantized. The RAG pipeline
> (`app/chatbot/rag.py`) therefore does retrieval locally (FAISS + small multilingual
> sentence-transformer, CPU-friendly) and calls the free **Hugging Face Inference API** for
> generation. If you deploy on your own GPU box instead, set `LOCAL_GENERATION=True` and the
> same code path loads the model locally via `transformers` + `bitsandbytes` 4-bit — see the
> `_load_local_pipeline()` function.

---

## ☁️ Free-Tier Deployment

### 1. Database — Supabase
1. Create a free project at https://supabase.com.
2. Project Settings → Database → copy the **Connection String (URI)** → this is your
   `DATABASE_URL`.
3. Either run `migrations/schema.sql` in the Supabase SQL Editor, **or** let Flask-Migrate do it
   (see Render step 4 below) — don't do both.

### 2. AI — Hugging Face
1. Create a free account, generate an access token, request access to the Llama-3.1-8B-Instruct
   model card (or pick any other free instruct model).
2. No hosting needed — the free Inference API handles generation; only embeddings run on Render.

### 3. Web app — Render.com
1. Push this repo to GitHub.
2. Render → New → Web Service → connect the repo.
3. Build command: `pip install -r requirements.txt`
   Start command is already in `Procfile`: `gunicorn run:app --bind 0.0.0.0:$PORT`
4. Add all variables from `.env.example` under Render → Environment.
5. The `Procfile`'s `release: flask db upgrade` runs migrations automatically on each deploy
   (requires `flask db init && flask db migrate` to have been committed once from local dev —
   or just import `migrations/schema.sql` manually via Supabase and skip Flask-Migrate).
6. After first deploy, open the Render **Shell** tab and run:
   ```bash
   flask seed-admin you@example.com yourStrongPassword "Your Name"
   flask build-byelaw-index   # after uploading the PDF via a one-off deploy or object storage
   ```

**Cost: $0/month** — Render free web service (spins down when idle), Supabase free Postgres
(500MB), Hugging Face free Inference API (rate-limited but sufficient for a single society).

---

## ⚖️ Legal / Compliance Notes

- Bye-law numbering and clause references follow the **Model Bye-laws for Co-operative Housing
  Societies, 2014**, framed under the **Maharashtra Co-operative Societies Act, 1960** and
  **Maharashtra Co-operative Societies Rules, 1961**. Always verify final clause numbers against
  your Society's own registered bye-laws, since some societies adopt amended/renumbered versions.
- This app **does not provide legal advice**. The AI Chatbot answers are generated from the
  uploaded Bye-laws PDF via RAG and should be verified by the Managing Committee / a qualified
  professional before being relied upon for legal or financial decisions.
- The `Model_Byelaws_2014.pdf` is **not bundled** with this repository — obtain the official copy
  from your Society records or the Office of the Commissioner for Co-operation & Registrar of
  Co-operative Societies, Maharashtra, and place it locally as documented above.

## 📄 License

MIT — see [LICENSE](LICENSE). Contributions welcome.
