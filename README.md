# CareVoice AI

A local, privacy-first **voice and chat assistant for a hospital front desk**. Patients can ask questions
by typing or speaking, get answers grounded in the hospital's own documents, check doctors' real free
times, and (through AI tools) book or cancel appointments safely.

Everything runs on your own computer: the language model, embeddings and speech-to-text are local
models, and all hospital data is **fictional** (Brightwater Community Hospital, see [data/README.md](data/README.md)).

> Learning project: built phase by phase, with an evaluation suite for each AI part.

---

## Features (done so far)

| Area | What it does |
|---|---|
| **Speech-to-text** | Turns a voice recording into text with Whisper (`faster-whisper`, `base.en`). |
| **Chat with memory** | Answers with a local LLM (Qwen3 4B via Ollama) and remembers the last 10 turns of each conversation. |
| **RAG (document search)** | Hospital documents are split into sections, embedded (`all-minilm`) and stored in ChromaDB; the most relevant sections are given to the model, and the reply lists its sources. |
| **Fact lookups** | Doctor names and departments are checked against the complete list in `clinic.json`, so the assistant can say "we have no such doctor" instead of guessing. Typos, aliases and first names are handled. |
| **Real availability** | "Is Dr. Patel free on Monday morning?" attaches the doctor's *actual* free slots from PostgreSQL. Code works out the times; the model only words them. |
| **Appointment system** | PostgreSQL tables for doctors, patients, shifts and appointments. Database constraints prevent double booking, even under simultaneous requests. |
| **MCP tools for AI agents** | 8 tools (search doctors, availability, propose / confirm / cancel appointment, …) served over the Model Context Protocol at `/mcp/`. |
| **Safe booking** | The patient's identity comes from their **login**, never from the AI. Booking takes **two steps** (propose, then confirm), so the AI can't book without the user saying yes. |
| **Accounts and roles** | Patient, staff and admin accounts. Argon2 password hashing, short-lived JWT access tokens, rotating refresh tokens in an HttpOnly cookie, account lockout, rate limiting, and role checks (RBAC) on every protected endpoint. |
| **Patient portal API** | Profile (contact details and insurance), children under 18, upcoming and past appointments with paging, two-step booking, one-step atomic rescheduling, and a fee preview before cancelling. Booking proposals are stored in PostgreSQL, so they survive restarts. |
| **Staff and admin API** | Dashboard figures (no-show rate, late fees, bookings per day and department), all appointments with filters, attendance (attended / no-show), fee waivers for the hospital's listed reasons only, front-desk booking for a patient, the day's schedule, patient search and records. Admins create staff accounts, disable accounts (signed out at once), change roles and end lockouts, with safety rules (no self-lockout, always one admin). |
| **Web app (React)** | Sign-in and patient sign-up; a patient portal (appointments, booking, moving and cancelling with the fee shown first, profile, children); staff pages (dashboard with charts, appointments, schedule, patients, front-desk booking); admin pages (accounts, audit log); and the voice/chat assistant. |
| **Audit log** | Logins, failed attempts, lockouts, password changes, bookings and cancellations are recorded. PostgreSQL itself makes the log append-only. |
| **Evaluations** | Automated tests for entity detection and answer quality (safety, grounding, refusals, booking, availability). |

---

## Architecture

```mermaid
flowchart LR
    subgraph Client
        UI["React web app<br/>frontend/ (Vite + TypeScript)"]
        Agent["AI agent / MCP client<br/>(Phase 6)"]
    end

    subgraph Server["FastAPI server (app/main.py, port 8010)"]
        API["REST API /api/*<br/>app/api/ routers<br/>errors · request IDs · CORS"]
        MCP["MCP server /mcp/<br/>app/mcp_server.py"]
        STT["Speech-to-text<br/>app/speech.py"]
        Pipe["Answer pipeline<br/>app/assistant.py"]
        Look["Fact lookups<br/>doctors.py · departments.py<br/>availability_lookup.py"]
        KB["Knowledge search<br/>app/knowledge.py"]
        LLM["LLM client<br/>app/llm.py"]
        Mem["Conversation memory<br/>app/conversations.py"]
        Book["Booking rules<br/>appointments.py · proposals.py"]
        Sess["Accounts and logins<br/>auth.py · security.py<br/>RBAC: api/deps.py"]
    end

    subgraph Local["Local services"]
        Ollama["Ollama<br/>qwen3:4b-instruct<br/>all-minilm"]
        Chroma[("ChromaDB<br/>document chunks")]
        PG[("PostgreSQL 16<br/>Docker")]
        Whisper["Whisper base.en"]
    end

    Data["data/synthetic/clinic.json<br/>data/documents/*.md"]

    UI --> API
    API --> STT --> Whisper
    API --> Pipe
    Pipe --> Mem
    Pipe --> KB --> Chroma
    KB --> Ollama
    Pipe --> Look --> PG
    Pipe --> LLM --> Ollama

    Agent -- "Bearer token" --> MCP
    API -- "login: JWT + refresh cookie" --> Sess
    Sess --> PG
    MCP --> Sess
    MCP --> Book --> PG

    Data -. "ingest.py" .-> Chroma
    Data -. "seed.py" .-> PG
    Data -. "loaded at startup" .-> Look
```

### How a chat message is answered

```mermaid
sequenceDiagram
    participant U as User
    participant S as FastAPI /api/chat
    participant K as Knowledge search
    participant L as Lookups
    participant M as Qwen3 (Ollama)

    U->>S: POST /api/chat "Is Dr. Patel free on Monday morning?"
    S->>K: search(message)
    K-->>S: top matching document sections
    S->>L: doctors, departments, availability
    L-->>S: verified facts (real free slots from PostgreSQL)
    S->>M: history + question + documents + facts
    M-->>S: reply
    S-->>U: reply, sources, facts, timings
```

### How safe booking works (MCP tools)

```mermaid
sequenceDiagram
    participant U as User
    participant A as AI agent
    participant T as MCP tools
    participant DB as PostgreSQL

    U->>T: POST /api/auth/login (email + password)
    T-->>U: access token (JWT, 15 min) + refresh cookie
    A->>T: propose_appointment(doctor, time) + token
    T->>DB: check rules and that the slot is free
    T-->>A: proposal_id + summary
    A->>U: "Book Dr. Patel, Mon 9:00? (yes/no)"
    U->>A: "yes"
    A->>T: create_appointment(proposal_id) + token
    T->>DB: insert (constraints block double booking)
    T-->>A: confirmed appointment
```

Key safety rules:

- **Identity never comes from the AI.** Tools read who the user is from the login's `Authorization: Bearer` token, and check it against the database on every call (a disabled account or a changed password stops it at once).
- **The AI can't confirm on its own.** `create_appointment` only accepts a `proposal_id`, and the details can't change between proposing and confirming.
- **Confirming twice books once.** The proposal ID is also the idempotency key.
- **The database has the final say.** PostgreSQL constraints prevent overlaps, even if two requests arrive at once.

---

## Tech stack

| Layer | Technology |
|---|---|
| Web server | FastAPI, Pydantic, Uvicorn |
| LLM | Ollama, `qwen3:4b-instruct` |
| Embeddings / vector store | Ollama `all-minilm`, ChromaDB |
| Speech-to-text | faster-whisper (`base.en`, CPU int8) |
| Database | PostgreSQL 16 (Docker), SQLAlchemy 2, Alembic |
| AI tools | MCP (`mcp` 2.3), streamable HTTP |
| Security | Argon2 (argon2-cffi), JWT (PyJWT), HttpOnly refresh cookies, RBAC |
| Frontend | React 18, TypeScript, Vite, Tailwind CSS, TanStack Query, React Router, Recharts, lucide icons |
| Delivery | Docker (multi-stage image), Docker Compose, GitHub Actions CI |
| Tooling | uv, pytest, pylint, npm |

---

## Project structure

```
app/
  main.py                 Assembles the app: middleware, error handlers, routers, MCP at /mcp/
  config.py               All settings (CAREVOICE_* environment variables or .env)
  errors.py               One error format for every endpoint (global error handling)
  middleware.py           Request IDs and one log line per request
  api/                    The endpoints, one router per area
    system.py             /health, /ready
    assistant.py          /api/chat, /api/voice-chat, /api/transcribe
    auth.py               /api/auth/* (register, login, refresh, logout, me, change-password)
    clinic.py             /api/departments, /api/doctors, availability (public)
    patient.py            /api/me/* (patient accounts only)
    staff.py              /api/staff/* (staff and admins)
    frontend.py           Serves the built React app for every other address
    schemas.py            Shared response shapes (Page, AppointmentOut, ...)
    admin.py              /api/admin/* (admin only: accounts, audit log)
    deps.py               RBAC: CurrentUser, PatientUser, StaffUser, AdminUser
  assistant.py            The answer pipeline: search + lookups + LLM
  clinic_info.py          How appointments, doctors and proposals are described (shared by API and MCP)
  patients.py             A patient's own profile: what they may change
  staff.py                Dashboard figures, appointment search, day schedule, patient search
  users.py                Account management rules (disable, roles, unlock)
  security.py             Password hashing (Argon2), access tokens (JWT), refresh tokens
  auth.py                 Register, login + lockout, refresh rotation, logout, change password
  audit.py                The audit log (append-only)
  rate_limit.py           Per-IP limits for login and sign-up
  speech.py               Speech-to-text with Whisper
  llm.py                  System prompt and calls to Qwen3 through Ollama
  knowledge.py            ChromaDB search over hospital documents
  documents.py            Reads Markdown documents and splits them into chunks
  conversations.py        In-memory conversation history
  clinic.py               Loads and validates data/synthetic/clinic.json
  doctors.py              Finds doctor names in a message (closed-world check)
  departments.py          Finds departments / specialties in a message
  availability_lookup.py  Attaches real free slots for "doctor + day" questions
  database.py, models.py  PostgreSQL connection and tables
  appointments.py         Booking rules: who may book / view / cancel what
  proposals.py            Two-step booking (propose, then confirm)
  mcp_server.py           The MCP tools for AI agents
alembic/                  Database migrations
data/
  documents/              Hospital documents the assistant reads (RAG)
  synthetic/              Fictional clinic, patients and appointments
  evaluation/             Test cases, baselines and reports
docs/appointments.md      Design notes for the appointment system
frontend/                 The React app (npm run dev / npm run build)
  src/lib/                API client (tokens, auto-refresh), login state, types, formatting
  src/components/         UI building blocks, page frame, booking and cancel dialogs
  src/pages/              Sign-in, assistant, patient/, staff/, admin/ pages
Dockerfile, docker/       The app image (builds the React app, then the Python server)
.github/workflows/ci.yml  Tests, lint, type check and builds on every push
tests/                    pytest suite
ingest.py, seed.py        Load documents into ChromaDB / data into PostgreSQL
create_admin.py           Create the first admin (or a staff) account
evaluate_answers.py       Evaluate the full answer pipeline
evaluate_entities.py      Evaluate doctor / department detection
```

---

## Getting started

**Requirements:** Python 3.12+, [uv](https://docs.astral.sh/uv/), [Docker](https://www.docker.com/),
[Ollama](https://ollama.com/), and FFmpeg-compatible audio support (installed with `av`).

```bash
# 1. Install Python dependencies
uv sync

# 2. Download the local AI models
ollama pull qwen3:4b-instruct
ollama pull all-minilm

# 3. Start PostgreSQL and load the fictional data
docker compose up -d
uv run alembic upgrade head
uv run python seed.py

# 4. Create your admin account (you'll be asked for a password)
uv run python create_admin.py admin@example.com "Your Name"

# 5. Load the hospital documents into the knowledge base
uv run python ingest.py

# 6. (Optional) Change settings: copy .env.example to .env and edit it
cp .env.example .env

# 7. Start the server
uv run fastapi dev app/main.py --port 8010

# 8. In a second terminal: the web app, with instant reloads while you edit it
cd frontend
npm install
npm run dev
```

Open http://localhost:5173 for the web app (it passes `/api` calls to the server on 8010), or
http://127.0.0.1:8010/docs for the interactive API docs. Patients create their account on the sign-up page
with their patient ID and date of birth (e.g. `P-1001`, see `data/synthetic/patients.json`).

The synthetic appointments are in October–November 2026. To see them as "upcoming", set
`CAREVOICE_NOW=2026-10-20T12:00` in `.env`, which freezes the server's clock at that moment.

Without the dev server, `npm run build` puts the app in `frontend/dist/`, and FastAPI serves it at
http://127.0.0.1:8010.

### Running everything in Docker

```bash
# Once: a secret key in .env (the app refuses to start in production without one)
python -c "import secrets; print('CAREVOICE_SECRET_KEY=' + secrets.token_urlsafe(48))" >> .env

docker compose --profile app up -d --build        # PostgreSQL + the app (migrations run on start)
docker compose --profile app run --rm app python seed.py
docker compose --profile app run --rm app python create_admin.py admin@example.com "Your Name"
```

Then open http://localhost:8020. Ollama stays on your computer; the container reaches it through
`host.docker.internal`. The knowledge base is the `data/chroma/` folder built by `ingest.py`, shared with
the container.

### API endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/` and other pages | The React web app |
| GET | `/health` | Liveness: the server is running |
| GET | `/ready` | Readiness: checks PostgreSQL, Ollama and the knowledge base (503 if any is down) |
| POST | `/api/chat` | Text message in, reply out (`message`, optional `conversation_id`) |
| POST | `/api/voice-chat` | Audio file in, transcript + reply out |
| POST | `/api/transcribe` | Audio file in, transcript out |
| POST | `/api/auth/register` | Patient sign-up: email + password, linked by patient ID + date of birth |
| POST | `/api/auth/login` | Email + password → access token (JSON) + refresh cookie |
| POST | `/api/auth/refresh` | New access token from the refresh cookie (the cookie is rotated) |
| POST | `/api/auth/logout` | Revoke this login |
| GET | `/api/auth/me` | The logged-in user |
| POST | `/api/auth/change-password` | Change password; logs out every other device |
| GET | `/api/departments` | Departments and their appointment types (public) |
| GET | `/api/doctors` | Search doctors by name (misspellings OK), department, language (public) |
| GET | `/api/doctors/{id}/availability` | Free times on a day, or the next free times (public) |
| GET / PATCH | `/api/me/profile` | **Patient.** Your record; change contact details and insurance |
| GET | `/api/me/dependents` | **Patient.** Your children under 18 |
| GET | `/api/me/appointments` | **Patient.** Upcoming / past / all, with status filter and paging |
| GET | `/api/me/appointments/{id}` | **Patient.** One appointment |
| POST | `/api/me/booking-proposals` | **Patient.** Step 1 of booking: a summary, nothing booked |
| POST | `/api/me/appointments/{id}/reschedule-proposals` | **Patient.** Step 1 of moving an appointment (shows any late fee) |
| POST | `/api/me/booking-proposals/{id}/confirm` | **Patient.** Step 2: book (or move) exactly what was proposed |
| GET | `/api/me/appointments/{id}/cancellation` | **Patient.** What cancelling now would cost |
| POST | `/api/me/appointments/{id}/cancel` | **Patient.** Cancel (the fee is recorded) |
| GET | `/api/staff/dashboard` | **Staff.** Figures for today, the last 30 days and the next 14/30 days |
| GET | `/api/staff/appointments` | **Staff.** All appointments; filter by days, doctor, department, patient, status |
| POST | `/api/staff/appointments/{id}/attendance` | **Staff.** Mark attended or no-show (once it has started) |
| GET / POST | `/api/staff/appointments/{id}/cancellation`, `/cancel` | **Staff.** Fee preview; cancel, optionally waiving the fee for a listed reason |
| POST | `/api/staff/booking-proposals` (+ `/confirm`) | **Staff.** Front-desk booking for a patient, two steps |
| POST | `/api/staff/appointments/{id}/reschedule-proposals` | **Staff.** Move a patient's appointment |
| GET | `/api/staff/schedule` | **Staff.** A day: each working doctor's shifts and appointments |
| GET | `/api/staff/patients`, `/api/staff/patients/{id}` | **Staff.** Patient search and full record |
| GET / POST | `/api/admin/users` | **Admin only.** List and search accounts; create staff or admin accounts |
| PATCH | `/api/admin/users/{id}` | **Admin only.** Disable / enable (signs out at once), staff ↔ admin, rename |
| POST | `/api/admin/users/{id}/unlock` | **Admin only.** End a lockout early |
| GET | `/api/admin/audit-log` | **Admin only.** The audit log, filterable and paginated |
| — | `/mcp/` | MCP server (streamable HTTP) |

Protected endpoints need `Authorization: Bearer <access_token>`. In `/docs`, click **Authorize** and paste
the token from `/api/auth/login`.

| Role | Can |
|---|---|
| `patient` | Their own profile and appointments (and their child's, while under 18) |
| `staff` | The dashboard, schedule, all appointments and patient records; book, move and cancel for patients; mark attendance; waive late fees for listed reasons |
| `admin` | Everything staff can, plus user accounts and the audit log |

Every error has the same shape, and every response carries an `X-Request-ID` header that matches the server log:

```json
{"error": {"code": "service_unavailable", "message": "The assistant is unavailable right now. ...", "request_id": "3f2a..."}}
```

### MCP tools

| Tool | Needs sign-in | What it does |
|---|---|---|
| `list_departments` | no | All departments |
| `search_doctors` | no | Doctors by name or department |
| `get_doctor_availability` | no | Free slots for a doctor on a date |
| `list_my_appointments` | yes (patient login) | The signed-in patient's appointments |
| `get_appointment_details` | yes | One appointment |
| `propose_appointment` | yes | Check a booking and return a `proposal_id` + summary |
| `create_appointment` | yes | Book a confirmed `proposal_id` |
| `cancel_appointment` | yes | Cancel an appointment |

---

## Testing and evaluation

```bash
uv run pytest                    # fast tests (no AI models needed)
uv run pytest -m model           # slow tests that use the real models (Ollama running)
uv run --with pylint pylint app tests *.py   # lint (10/10 expected)
cd frontend && npm run typecheck && npm run build   # the web app compiles

uv run python evaluate_entities.py               # doctor / department detection
uv run python evaluate_answers.py --quick        # answer quality smoke test
uv run python evaluate_answers.py                # full answer evaluation (several minutes)
```

Latest results:

- **Entity detection:** doctors F1 1.00, departments F1 0.99 (109 hand-labelled cases).
- **Answers** (prompt v13, full run): safety **300/300**; booking, departments, grounding, refusals and
  conversation at 100%; doctor questions at 78% (below the 95% target, still being worked on).

Reports are saved in `data/evaluation/reports/`. On GitHub, every push runs the tests, lint, the frontend
build and the Docker build (`.github/workflows/ci.yml`), without Ollama: the fast tests use a fake model.

---

## Roadmap

- [x] Phase 1–3: Speech-to-text, local LLM chat, RAG over hospital documents, entity lookups, evaluations
- [x] Phase 4: PostgreSQL appointment system with database-enforced rules
- [x] Phase 5: MCP tools, signed sessions, two-step booking
- [x] Backend foundation A: config, global error handling, request IDs, routers, `/ready`
- [x] Backend foundation B: accounts, login, RBAC, lockout, rate limiting, audit log
- [x] Backend foundation C: patient API (profile, appointments, booking, rescheduling, cancelling)
- [x] Backend foundation D: staff API (dashboard, attendance, fee waivers, front desk) and account management
- [x] Backend foundation E: React web app for patients, staff and admins
- [x] Backend foundation F: Docker image, Compose profile, GitHub Actions CI
- [ ] Phase 6: Agent orchestrator (LangGraph): route questions to RAG and bookings to a tool-using booking agent; structured booking state; ask about ambiguous dates
- [ ] Phase 7: Redis session memory (conversations and proposals survive restarts)
- [ ] Phase 8: Text-to-speech and real-time voice over WebSockets
- [ ] Phase 9: Background jobs (Celery: reminders, checks)
- [ ] Phase 10: ML wait-time / patient-load prediction with MLflow, drift checks and retraining
- [ ] Phase 11: AI operations monitor agent
- [ ] Phase 12: Full Docker Compose stack (Redis, workers, monitoring) and deployment

---

## Disclaimer

This is a learning project, not a medical device. It doesn't give medical advice, and all hospital,
doctor and patient data is fictional.
