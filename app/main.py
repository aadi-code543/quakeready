"""
main.py - the web server (FastAPI).

Run it from the quakeready folder with:
    python -m uvicorn app.main:app --reload
then open http://127.0.0.1:8000 in a browser.

Routes:
    GET  /                  the web page (static/index.html)
    POST /api/analyze       upload a photo, get the full analysis back
    POST /api/recalculate   redo the physics (and the rocking simulation)
                            after the user edits items
    GET  /api/shaking       look up shaking for an address on its own
    GET  /healthz           "I'm alive" check that the hosting service pings

Accounts (see accounts.py):
    POST   /api/auth/signup     make an account (and sign in)
    POST   /api/auth/signin     sign in
    POST   /api/auth/signout    sign out
    GET    /api/auth/me         who is signed in (or null)
    PATCH  /api/auth/me         change name and/or password
    DELETE /api/auth/me         delete the account and all saved rooms
    GET    /api/rooms           list my saved rooms
    POST   /api/rooms           save a room
    GET    /api/rooms/{id}      open a saved room
    PUT    /api/rooms/{id}      update a saved room
    PATCH  /api/rooms/{id}      rename a saved room
    DELETE /api/rooms/{id}      delete a saved room
"""

from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import accounts, detector, shaking
from .analyze import analyze_photo, evaluate

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB is plenty for a phone photo

app = FastAPI(title="QuakeReady")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.on_event("startup")
def load_model_early():
    """On the website, load the ONNX model while the server starts (about a
    second) so the first visitor's scan isn't slower than the rest. Also open
    the accounts database so a bad DATABASE_URL shows up right away."""
    if detector.use_onnx():
        detector._load_onnx()
    accounts.db()


@app.exception_handler(accounts.AccountError)
def account_error(request: Request, err: accounts.AccountError):
    return JSONResponse({"detail": str(err)}, status_code=err.status)


@app.get("/healthz")
def healthz():
    return {"ok": True}


# The site is one page with several "views" (home, scan, my rooms, account,
# how it works). Each view has its own address so links and the back button
# work; they all serve the same index.html and app.js shows the right view.
PAGES = ["/", "/scan", "/rooms", "/account", "/signin", "/signup", "/how-it-works"]


def home():
    return FileResponse(STATIC_DIR / "index.html")


for _path in PAGES:
    app.add_api_route(_path, home, methods=["GET"], include_in_schema=False)


@app.post("/api/analyze")
async def analyze(photo: UploadFile = File(...),
                  address: str = Form(""),
                  floor: int = Form(1),
                  total_floors: int = Form(1),
                  scenario: str = Form("design"),
                  quake_type: str = Form("cascadia"),
                  budget: int = Form(25)):
    data = await photo.read()
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Photo is too large (15 MB max).")
    try:
        return analyze_photo(data, address, floor, total_floors, scenario, quake_type, budget)
    except ValueError as err:
        raise HTTPException(400, str(err))


class RecalcRequest(BaseModel):
    """What the browser sends back after the user edits something."""
    items: list[dict]
    pga: float
    floor: int = 1
    total_floors: int = 1
    scenario: str = "design"
    quake_type: str = "cascadia"   # kind of shaking for the rocking simulation
    budget: int = 25               # dollars, for the "buy these first" plan


@app.post("/api/recalculate")
def recalculate(req: RecalcRequest):
    for item in req.items:
        # Basic sanity limits so a typo can't break the math.
        item["height_in"] = min(max(float(item["height_in"]), 1), 200)
        item["depth_in"] = min(max(float(item["depth_in"]), 0.5), 100)
    return evaluate(req.items, req.pga, req.floor, req.total_floors, req.scenario,
                    req.quake_type, req.budget)


@app.get("/api/shaking")
def get_shaking(address: str = ""):
    return shaking.lookup(address)


# ------------------------------------------------------------------ accounts

COOKIE = "qr_session"


def current_user(request: Request) -> dict | None:
    return accounts.user_for_token(request.cookies.get(COOKIE))


def require_user(request: Request) -> dict:
    user = current_user(request)
    if not user:
        raise HTTPException(401, "Please sign in first.")
    return user


def _set_session_cookie(request: Request, response: Response, user_id: str):
    token = accounts.start_session(user_id)
    # HttpOnly: page scripts can't read it. SameSite=Lax: other websites can't
    # make your browser send it with a form post. Secure: only over https
    # (Render tells us the original scheme in X-Forwarded-Proto).
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(COOKIE, token, max_age=accounts.SESSION_DAYS * 86400,
                        httponly=True, samesite="lax", secure=https, path="/")


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "")


class SignUp(BaseModel):
    name: str
    email: str
    password: str


class SignIn(BaseModel):
    email: str
    password: str


class AccountUpdate(BaseModel):
    name: str | None = None
    current_password: str | None = None
    new_password: str | None = None


class AccountDelete(BaseModel):
    password: str


@app.post("/api/auth/signup")
def sign_up(body: SignUp, request: Request, response: Response):
    user = accounts.sign_up(body.name, body.email, body.password)
    _set_session_cookie(request, response, user["id"])
    return {"user": user}


@app.post("/api/auth/signin")
def sign_in(body: SignIn, request: Request, response: Response):
    user = accounts.sign_in(body.email, body.password, _client_ip(request))
    _set_session_cookie(request, response, user["id"])
    return {"user": user}


@app.post("/api/auth/signout")
def sign_out(request: Request, response: Response):
    accounts.end_session(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(request: Request):
    return {"user": current_user(request)}


@app.patch("/api/auth/me")
def update_me(body: AccountUpdate, user: dict = Depends(require_user)):
    if body.new_password:
        accounts.change_password(user["id"], body.current_password or "", body.new_password)
    if body.name is not None:
        user = accounts.rename(user["id"], body.name)
    return {"user": user}


@app.delete("/api/auth/me")
def delete_me(body: AccountDelete, response: Response, user: dict = Depends(require_user)):
    accounts.delete_account(user["id"], body.password)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


class RoomSave(BaseModel):
    """A saved room is the scan result plus the settings it was made with,
    so opening it later shows exactly what the person saw."""
    name: str
    data: dict
    thumbnail: str = ""
    score: int | None = None


class RoomRename(BaseModel):
    name: str


@app.get("/api/rooms")
def list_rooms(user: dict = Depends(require_user)):
    return {"rooms": accounts.list_rooms(user["id"])}


@app.post("/api/rooms")
def save_room(body: RoomSave, user: dict = Depends(require_user)):
    return accounts.save_room(user["id"], body.name, body.data, body.thumbnail, body.score)


@app.get("/api/rooms/{room_id}")
def open_room(room_id: str, user: dict = Depends(require_user)):
    return accounts.get_room(user["id"], room_id)


@app.put("/api/rooms/{room_id}")
def update_room(room_id: str, body: RoomSave, user: dict = Depends(require_user)):
    return accounts.save_room(user["id"], body.name, body.data, body.thumbnail, body.score, room_id)


@app.patch("/api/rooms/{room_id}")
def rename_room(room_id: str, body: RoomRename, user: dict = Depends(require_user)):
    return accounts.rename_room(user["id"], room_id, body.name)


@app.delete("/api/rooms/{room_id}")
def delete_room(room_id: str, user: dict = Depends(require_user)):
    accounts.delete_room(user["id"], room_id)
    return {"ok": True}
