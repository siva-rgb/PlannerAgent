# Planner Agent

An AI-powered research and analysis assistant built with **LangGraph**, **FastAPI**, and a streaming chat UI. Users sign up, log in, and get a personal conversation history — the agent breaks down any question into a step-by-step plan, executes each step with tools, and delivers a structured final report streamed live to the browser.

---

## Screenshots

| Login | Chat |
|-------|------|
| Sign in / Sign up with username+password or Google OAuth | Live streaming plan execution with per-user conversation history |

---

## Features

- **Multi-node LangGraph agent** — Planner → Executor → Tools → Finalizer pipeline
- **Live streaming** — plan steps, tool calls, and tokens stream to the browser via SSE
- **Per-user conversation history** — every chat is saved and scoped to the logged-in user
- **Full authentication system**
  - Username + password (bcrypt hashed)
  - JWT access tokens (30-minute expiry)
  - Refresh tokens (7-day, httpOnly cookie, auto-rotated)
  - Google OAuth 2.0
- **Rename, delete, and resume** past conversations
- **Built-in tools** — Wikipedia search, calculator, current year, year extractor
- **Rate-limit resilience** — exponential backoff on GitHub Models 429 errors

---

## Project Structure

```
planner_app/
├── main.py                 # FastAPI app — auth routes, conversation API, SSE streaming
├── multi_node_agent.py     # LangGraph agent — nodes, tools, graph definition
├── requirements.txt        # Python dependencies
├── .env.example            # Environment variable template
├── .gitignore
└── static/
    ├── index.html          # Main chat UI (auth-guarded, 3-column layout)
    └── login.html          # Sign in / Sign up page
```

---

## Architecture

### Agent Graph

```
[START]
   │
   ▼
planner          Breaks the user query into an ordered list of steps
   │
   ▼
executor ◄───────────────────────────────┐
   │                                     │
   ├── has tool calls? ──► tools ────────┘
   │
   ├── more steps? ──► executor (loop)
   │
   └── all done? ──► finalizer ──► [END]
```

### Agent State

| Field | Type | Description |
|---|---|---|
| `messages` | `List[BaseMessage]` | Full message history (append-only) |
| `plan` | `List[str]` | Ordered steps produced by the planner |
| `current_task_no` | `int` | Index of the step currently executing |
| `result` | `List[str]` | Accumulated results from each step |
| `final_answer` | `str` | Synthesised report from the finalizer |

### SSE Event Protocol

The backend streams the following events to the frontend:

| Event | Payload | UI action |
|---|---|---|
| `plan` | `{ steps: [...] }` | Renders step list in workflow sidebar |
| `step_start` | `{ index, text }` | Highlights active step |
| `token` | `{ content }` | Appends to live draft bubble |
| `tool_start` | `{ tool, input }` | Logs tool call in sidebar |
| `tool_end` | `{ result }` | Shows tool result in sidebar |
| `final` | `{ content }` | Replaces draft with rendered markdown report |
| `error` | `{ message }` | Displays error in chat |

### Database Schema (SQLite)

```sql
users             -- id, username, email, password_hash, google_id, avatar_url
refresh_tokens    -- token, user_id, expires_at
conversations     -- id, user_id, title, created_at, updated_at
messages          -- id, conversation_id, role, content, created_at
```

All conversation queries filter by `user_id` — users can only see their own data.

---

## Getting Started

### Prerequisites

- Python 3.10+
- A [GitHub Models](https://github.com/marketplace/models) API key
- (Optional) Google OAuth credentials for social login

### 1. Clone and install

```bash
git clone <your-repo-url>
cd planner_app

python -m venv venv

# Windows
venv\Scripts\activate

# macOS / Linux
source venv/bin/activate

pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
```

Open `.env` and fill in:

```env
# Required
MODEL_API_KEY=your_github_models_api_key
SECRET_KEY=your_random_secret_key_min_32_chars

# Optional — change the model
MODEL_NAME=openai/gpt-4o-mini

# Optional — Google OAuth (For Implimenting OAuth)
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=http://localhost:8000/api/auth/google/callback
FRONTEND_URL=http://localhost:8000
```

To generate a strong `SECRET_KEY`:
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

### 3. Run

```bash
python main.py
```

Then open **http://localhost:8000** in your browser.

For hot-reload during development:
```bash
uvicorn main:app --reload --port 8000
```

> **Note:** The database file `conversations.db` is created automatically on first run. If you see a schema error, delete `conversations.db` — the app will rebuild it with the correct schema.

---

## API Reference

### Auth

| Method | Endpoint | Description | Auth required |
|--------|----------|-------------|---------------|
| `POST` | `/api/auth/register` | Create account | No |
| `POST` | `/api/auth/login` | Login with username/password | No |
| `POST` | `/api/auth/refresh` | Get new access token via refresh cookie | No |
| `POST` | `/api/auth/logout` | Revoke refresh token | Yes |
| `GET` | `/api/auth/me` | Get current user profile | Yes |


### Conversations

All conversation endpoints require a `Bearer` token in the `Authorization` header.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/new-session` | Create a new conversation + LangGraph thread |
| `POST` | `/api/chat-stream` | Stream agent response (SSE) |
| `GET` | `/api/conversations` | List all conversations for current user |
| `GET` | `/api/conversations/{id}` | Get conversation + message history |
| `POST` | `/api/conversations/{id}/rename` | Rename a conversation |
| `DELETE` | `/api/conversations/{id}` | Delete a conversation |

### Example login request

```bash
curl -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username": "alice", "password": "mypassword"}'
```

Response:
```json
{
  "access_token": "eyJ...",
  "token_type": "bearer",
  "expires_in": 1800,
  "user": { "id": "...", "username": "alice", "email": null, "avatar_url": null }
}
```
---

## Tools

The agent has access to four built-in tools:

| Tool | Description |
|------|-------------|
| `wikipedia_tool` | Searches Wikipedia and returns a 5-sentence summary |
| `calculator_tool` | Safely evaluates mathematical expressions |
| `current_year_tool` | Returns the current year |
| `extract_year_tool` | Extracts a 4-digit year from a text string |

To add a new tool, define it in `multi_node_agent.py` using the `@tool` decorator and add it to `tool_list`.

---

## Configuration Reference

| Variable | Default | Description |
|----------|---------|-------------|
| `MODEL_API_KEY` | — | GitHub Models API key (required) |
| `MODEL_NAME` | `openai/gpt-4o-mini` | Model to use |
| `SECRET_KEY` | — | JWT signing secret (required) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | Access token lifetime |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh token lifetime |
| `FRONTEND_URL` | `http://localhost:8000` | Base URL for OAuth redirects |

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Agent framework | LangGraph + LangChain |
| LLM | GitHub Models (GPT-4o-mini) |
| Backend | FastAPI + Uvicorn |
| Auth | JWT (python-jose) + bcrypt (passlib) + Google OAuth |
| Database | SQLite (via Python built-in `sqlite3`) |
| Streaming | Server-Sent Events (SSE) |
| Frontend | Vanilla HTML/CSS/JS (no framework) |

---

## License

MIT