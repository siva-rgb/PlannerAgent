"""FastAPI backend — Planner Agent with Full Authentication convversation save in the database"""
import os, json, secrets
from fastapi import FastAPI, Request, HTTPException, Depends, Response, Cookie
from typing import AsyncGenerator
from multi_node_agent import build_graph
from fastapi.responses import HTMLResponse, StreamingResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from langchain_core.messages import AIMessage, HumanMessage
import uuid
from typing import Optional, List
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
import json
import asyncio
from pydantic import BaseModel, EmailStr
from contextlib import contextmanager
import sqlite3
from datetime import datetime, timedelta

from jose import jwt, JWTError
from passlib.context import CryptContext
import httpx

SECRET_KEY= os.getenv("SECRET_KEY", secrets.token_hex(32))
ALGORITHM= "HS256"
ACCESS_TOKEN_EXPIRE= int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))    # minutes
REFRESH_TOKEN_EXPIRE= int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS",   "7")) 


app= FastAPI(title="Agent AI with Planner")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

templates= Jinja2Templates(directory="static")

# Implimentation of pasward hashing
pwd_ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")

def hash_password(plain: str)->str:
    return pwd_ctx.hash(plain)

def verify_password(plain:str, hashed:str):
    return pwd_ctx.verify(plain, hashed)

#====================================
# JWT Helpers
#====================================

def jwt_token_creation(user_id: str)->str:
    expire= datetime.now() + timedelta(minutes= ACCESS_TOKEN_EXPIRE)
    return jwt.encode({"sub": user_id,"exp":expire, "type":"access"},SECRET_KEY,algorithm=ALGORITHM)

def jwt_refresh_token(user_id:str)-> str:
    expire= datetime.now() + timedelta(days= REFRESH_TOKEN_EXPIRE)
    return jwt.encode({"sub":user_id, "exp":expire,"type":"refresh"}, SECRET_KEY, algorithm=ALGORITHM)

def decode_token(token: str) -> dict:
    """Raises JWTError on invalid/expired tokens."""
    return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])

# setting up the db for saving the past conversation from the user
DB_NAME="conversations.db"
#-------------Initialize the Database--------------------
def db_init():
    """Create tables and run migrations on startup."""
    with sqlite3.connect(DB_NAME) as conn:

        # Step 1: create all tables first, indexes last 
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id            TEXT PRIMARY KEY,
                username      TEXT UNIQUE NOT NULL,
                email         TEXT UNIQUE,
                password_hash TEXT,
                google_id     TEXT UNIQUE,
                avatar_url    TEXT,
                created_at    TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS refresh_tokens (
                token      TEXT PRIMARY KEY,
                user_id    TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS conversations (
                id         TEXT PRIMARY KEY,
                title      TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id              TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                role            TEXT NOT NULL,
                content         TEXT NOT NULL,
                created_at      TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            );
        """)
        conn.commit()

        # # ── Step 2: add user_id column if it doesn't exist yet ────────────────
        # # This handles both a fresh DB and an old DB missing the column.
        # existing_cols = [
        #     row[1] for row in
        #     conn.execute("PRAGMA table_info(conversations)").fetchall()
        # ]
        # if "user_id" not in existing_cols:
        #     # Add nullable first (SQLite cannot add NOT NULL without a default)
        #     conn.execute("ALTER TABLE conversations ADD COLUMN user_id TEXT")
        #     conn.commit()

        # # ── Step 3: create indexes now that all tables + columns exist ─────────
        # conn.executescript("""
        #     CREATE INDEX IF NOT EXISTS idx_conversations_user ON conversations(user_id);
        #     CREATE INDEX IF NOT EXISTS idx_messages_conv      ON messages(conversation_id);
        #     CREATE INDEX IF NOT EXISTS idx_refresh_user       ON refresh_tokens(user_id);
        # """)
        # conn.commit()

        # # ── Step 4: purge orphaned conversations (NULL user_id or stale owner) ─
        # conn.execute("""
        #     DELETE FROM conversations
        #     WHERE user_id IS NULL
        #        OR user_id = ''
        #        OR user_id NOT IN (SELECT id FROM users)
        # """)
        # conn.commit()

#-------------------Get the Database---------------------
@contextmanager
def get_db():
    conn= sqlite3.connect(DB_NAME)
    conn.row_factory= sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
    finally:
        conn.close()

def now_iso() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

#======================================================
# Auth dependency — extracts + validates JWT from Authorization header
# verify the current user
#======================================================
bearer_scheme = HTTPBearer(auto_error=False)

def current_user(cred:Optional[HTTPAuthorizationCredentials]=Depends(bearer_scheme))-> dict:
    """
    Dependency: validates the Bearer JWT and returns the user row.
    Raises 401 if missing, invalid, or expired.
    """
    if not cred:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload= decode_token(cred.credentials)
        if payload.get("type") != "access":
            raise JWTError("Wrong token type")
        user_id = payload["sub"]
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")

    with get_db() as db:
        user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return dict(user)

class RegisterRequest(BaseModel):
    username: str
    email:    Optional[str] = None
    password: str

class LoginRequest(BaseModel):
    username: str          # accepts username OR email
    password: str

class RefreshRequest(BaseModel):
    refresh_token: str

class StreamChatRequest(BaseModel):
    user_response: str
    session_id: str
    conversation_id: str 

class StreamThreadResponse(BaseModel):
    session_id:str
    conversation_id:str

class ConversationMeta(BaseModel):
    id:         str
    title:      str
    created_at: str
    updated_at: str

class MessageRecord(BaseModel):
    id:              str
    conversation_id: str
    role:            str
    content:         str
    created_at:      str

class ConversationDetail(BaseModel):
    conversation: ConversationMeta
    messages:     List[MessageRecord]

class RenameRequest(BaseModel):
    title: str

    
# streaming 

graph= build_graph()


# ── SSE helper ────────────────────────────────────────────────────────────────
def sse(data: str)-> str:
    """Format a dict as an SSE data line."""
    return f"data: {json.dumps(data)}\n\n"

# ── Streaming agent runner ────────────────────────────────────────────────────
async def stream_agent(message: str, 
                       thread_id: str, 
                       conversation_id:str) -> AsyncGenerator[str, None]:
    """
    Yields SSE events:
      {"type": "plan",       "steps": [...]}           ← full plan from planner
      {"type": "step_start", "index": N, "text": "…"}  ← executor starting step N
      {"type": "token",      "content": "…"}           ← streamed LLM token
      {"type": "tool_start", "tool": "…", "input": {}} ← tool being called
      {"type": "tool_end",   "result": "…"}            ← tool result
      {"type": "final",      "content": "…"}           ← complete final answer
      {"type": "error",      "message": "…"}
    """
    config = {"configurable": {"thread_id": thread_id}}
    current_node  = None
    step_index    = -1
    plan_sent     = False
    captured_plan = []
    final_content=""

    # call the database and save the result immidiately
    with get_db() as db:
        db.execute("INSERT INTO messages (id, conversation_id, role, content, created_at) values (?,?,?,?,?)",(str(uuid.uuid4()), conversation_id, "user", message, now_iso())
        )

        # if conversation getting updated
        db.execute("UPDATE conversations SET updated_at=? where id=?",
                   (now_iso(), conversation_id))
        
        db.commit()


    try:
        async for event in graph.astream_events(
            {"messages": [HumanMessage(content=message)]},
            config=config,
            version="v2",
        ):
            kind      = event["event"]
            node_name = event.get("metadata", {}).get("langgraph_node", "")

            # ── Track node transitions ────────────────────────────────────
            if kind == "on_chain_start" and node_name and node_name != current_node:
                current_node = node_name

            # ── Capture plan after planner node finishes ──────────────────
            if kind == "on_chain_end" and node_name == "planner":
                output = event["data"].get("output", {})
                plan   = output.get("plan", [])
                if plan and not plan_sent:
                    captured_plan = plan
                    yield sse({"type": "plan", "steps": plan})
                    plan_sent = True

            # ── Detect executor starting a new step ───────────────────────
            if kind == "on_chain_start" and node_name == "executor":
                step_index += 1
                if captured_plan and step_index < len(captured_plan):
                    yield sse({
                        "type":  "step_start",
                        "index": step_index,
                        "text":  captured_plan[step_index],
                    })

            # ── Streamed LLM tokens ───────────────────────────────────────
            if kind == "on_chat_model_stream":
                chunk = event["data"]["chunk"]
                if chunk.content:
                    yield sse({"type": "token", "content": chunk.content})

            # ── Tool call started ─────────────────────────────────────────
            elif kind == "on_tool_start":
                yield sse({
                    "type":  "tool_start",
                    "tool":  event["name"],
                    "input": event["data"].get("input", {}),
                })

            # ── Tool call finished ────────────────────────────────────────
            elif kind == "on_tool_end":
                output      = event["data"].get("output", "")
                result_text = output.content if hasattr(output, "content") else str(output)
                yield sse({"type": "tool_end", "result": result_text})

            # ── Finalizer finished — emit the full final answer ───────────
            if kind == "on_chain_end" and node_name == "finalizer":
                output = event["data"].get("output", {})
                answer = output.get("final_answer", "")
                if answer:
                    final_content=answer
                    yield sse({"type": "final", "content": answer})

            await asyncio.sleep(0)

    except Exception as e:
        yield sse({"type": "error", "message": str(e)})

    #_____________Save the Final answer to DB_____________________
    if final_content:
        with get_db() as db:
            db.execute("INSERT INTO messages (id, conversation_id, role, content, created_at) values (?,?,?,?,?)",(str(uuid.uuid4()), conversation_id, "agent", final_content, now_iso())
            )

            #set first 60 character message as title
            db.execute("UPDATE conversations SET updated_at=? , title=CASE WHEN title='Untitled' THEN ? ELSE title END WHERE id=?", (now_iso(), message[:60] + ("…" if len(message) > 60 else ""), conversation_id)
            )

            db.commit()

    yield "data: [DONE]\n\n"

#-----------------------------------
# Auth helper — build token response + set refresh cookie
#-----------------------------------
def _auth_response(user: dict, response:Response)-> dict:
    access= jwt_token_creation(user['id'])
    refresh= jwt_refresh_token(user['id'])

    with get_db() as db:
        expires= (datetime.now() + timedelta(days=REFRESH_TOKEN_EXPIRE)).strftime("%Y-%m-%dT%H:%M:%SZ")

        db.execute("INSERT INTO refresh_tokens (token, user_id, expires_at) values(?,?,?)",
                   (refresh,user['id'],expires)
        )

        db.commit()

    # Set httpOnly cookie for refresh token (XSS-safe)
    response.set_cookie(
        key="refresh_token",
        value=refresh,
        httponly=True,
        secure=False, #make True in production
        samesite="lax",
        max_age=REFRESH_TOKEN_EXPIRE*86400,
        path="/api/auth/refresh"
    )
    return {
        "access_token": access,
        "token_type":   "bearer",
        "expires_in":   ACCESS_TOKEN_EXPIRE * 60,
        "user": {
            "id":         user["id"],
            "username":   user["username"],
            "email":      user.get("email"),
            "avatar_url": user.get("avatar_url"),
        },
    }




#--------ROUTES---------

@app.on_event("startup")
def app_startup():
    db_init()

@app.post("/api/health")
async def health():
    return {"status":"ok"}

#----------------------------
# api route for authentication 
#----------------------------
# user registration
@app.post("/api/auth/register")
async def user_signup(body: RegisterRequest, response:Response):
    # check if user name and password is valid
    if len(body.username)<3:
        raise HTTPException(status_code=400, detail="Username must be at least 3 characters")
    if len(body.password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters")
    
    # insert the username and password hash into the db
    with get_db() as db:
        # check if the urename and email is already exist
        exsist= db.execute("SELECT id from users where username=? or (email is not null and email=?)",(body.username.strip(), body.email or "")).fetchone()

        if exsist:
            raise HTTPException(status_code=400,detail="Username or email already taken")
        
        # insert 
        user_id= str(uuid.uuid4())
        db.execute("INSERT INTO users (id, username, email, password_hash, created_at) VALUES (?,?,?,?,?)",
                    (user_id, body.username.strip(), body.email or None, hash_password(body.password), now_iso())
        )

        db.commit()

        user= db.execute("SELECT * from users where id=?", (user_id,)).fetchone()

    return _auth_response(dict(user),response)

# user login
@app.post("/api/auth/login")
async def user_login(body: LoginRequest, response:Response):
    with get_db() as db:
        user= db.execute(" SELECT * FROM users where username=? or email=?",(body.username, body.username)).fetchone()

    if not user or not user["password_hash"]:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    return _auth_response(dict(user), response)

# refresh token
@app.post("/api/auth/refresh")
async def user_refresh(response:Response,
                       refresh_token:Optional[str]= Cookie(default=None),
                       body:Optional[RefreshRequest]=None):
    """
    Accepts refresh token from httpOnly cookie (preferred) or request body.
    Returns a new access token.
    """
    auth_token= refresh_token or body.refresh_token
    if not auth_token:
        raise HTTPException(status_code=401, detail="No refresh token provided")
    
    try:
        payload= decode_token(auth_token)

        if payload.get("type") != "refresh":
            raise JWTError()
        user_id= payload["sub"]
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
    with get_db() as db:
        stored = db.execute(
            "SELECT * FROM refresh_tokens WHERE token=? AND user_id=?",
            (auth_token, user_id)).fetchone()
        if not stored:
            raise HTTPException(status_code=401, detail="Refresh token revoked")
 
        user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
 
        # Rotate: delete old, issue new
        db.execute("DELETE FROM refresh_tokens WHERE token=?", (auth_token,))
        db.commit()

    return _auth_response(dict(user),response)

# logout from the system
@app.post("/api/auth/logout")
async def user_logout(response: Response,
                      refresh_token: Optional[str]= Cookie(default=None),
                      current_user: dict=Depends(current_user)):
    if refresh_token:

        with get_db() as db:
            db.execute("DELETE FROM refresh_tokens WHERE token=? AND user_id=?",
                       (refresh_token, current_user["id"]))
            db.commit()
        response.delete_cookie("refresh_token", path="/api/auth/refresh")

    return {"ok":True}

# get current user profile
@app.get("/api/auth/me")
async def get_me(response: dict= Depends(current_user)):
    return response

# api for streaming result in the ui
@app.post("/api/new-session", response_model=StreamThreadResponse)
async def new_session(user: dict = Depends(current_user)):
    """
    Creates both a LangGraph thread ID and a DB conversation record.
    Conversation is scoped to the authenticated user.
    """
    thread_id       = str(uuid.uuid4())
    conversation_id = str(uuid.uuid4())
    ts = now_iso()
    with get_db() as db:
        db.execute(
            "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
            (conversation_id, user["id"], "Untitled", ts, ts)
        )
        db.commit()
    return {"session_id": thread_id, "conversation_id": conversation_id}

@app.post("/api/chat-stream")
async def chat_stream(request: StreamChatRequest, user: dict = Depends(current_user)):
    if not request.user_response.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    # Verify this conversation belongs to the requesting user
    with get_db() as db:
        conv = db.execute(
            "SELECT id FROM conversations WHERE id=? AND user_id=?",
            (request.conversation_id, user["id"])
        ).fetchone()
    if not conv:
        raise HTTPException(status_code=403, detail="Access denied")
    return StreamingResponse(
        stream_agent(request.user_response, request.session_id, request.conversation_id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

#------------get conversation list -----------------
@app.get("/api/conversations", response_model=List[ConversationMeta])
async def list_conversation(user: dict = Depends(current_user)):
    with get_db() as db:
        rows = db.execute(
            "SELECT id, title, created_at, updated_at FROM conversations WHERE user_id=? ORDER BY updated_at DESC",
            (user["id"],)
        ).fetchall()
    return [dict(r) for r in rows]

#-------------get conversation details-------------------
@app.get("/api/conversations/{conv_id}", response_model=ConversationDetail)
async def get_conversation(conv_id: str, user: dict = Depends(current_user)):
    with get_db() as db:
        conv = db.execute(
            "SELECT id, title, created_at, updated_at FROM conversations WHERE id=? AND user_id=?",
            (conv_id, user["id"])
        ).fetchone()
        if conv is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        msg = db.execute(
            "SELECT id, conversation_id, role, content, created_at FROM messages WHERE conversation_id=? ORDER BY created_at ASC",
            (conv_id,)
        ).fetchall()
    return {"conversation": dict(conv), "messages": [dict(m) for m in msg]}

# ── Rename ────────────────────────────────────────────────────────────────────
@app.post("/api/conversations/{conv_id}/rename")
async def rename_conversation(conv_id: str, body: RenameRequest, user: dict = Depends(current_user)):
    with get_db() as db:
        result = db.execute(
            "UPDATE conversations SET title=?, updated_at=? WHERE id=? AND user_id=?",
            (body.title.strip()[:80], now_iso(), conv_id, user["id"])
        )
        db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"ok": True}


# ── Delete ────────────────────────────────────────────────────────────────────
@app.delete("/api/conversations/{conv_id}")
async def delete_conversation(conv_id: str, user: dict = Depends(current_user)):
    with get_db() as db:
        result = db.execute(
            "DELETE FROM conversations WHERE id=? AND user_id=?",
            (conv_id, user["id"])
        )
        db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"ok": True}


@app.get("/login.html", response_class=HTMLResponse)
async def login_page(request:Request):
    return templates.TemplateResponse(
        "login.html",
        {"request":request}
        )

@app.get("/", response_class=HTMLResponse)
async def get_home(request: Request):
    return templates.TemplateResponse(
        "index.html",
        {"request": request}
    )

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)