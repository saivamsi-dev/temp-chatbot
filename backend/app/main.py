"""HTTP API for the onboarding chat. Every /onboarding call returns a Turn: what the UI should show next."""
import hashlib
import os
import secrets
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, flow, pincode, rules, shopzzy

pincode.local()  # load the ~19k pincodes (about 1.5 s) at startup, not on a seller's first lookup

UPLOAD_DIR = db.images_dir()  # seller_data/images/<phone>/...
if not db.cloud:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_UPLOAD = 5 * 1024 * 1024
IMAGE_MAGIC = {b"\xff\xd8\xff": "jpg", b"\x89PNG\r\n\x1a\n": "png"}
IMAGE_TYPES = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

app = FastAPI(title="Shopzzy onboarding API", version="1.0")
# Auth is a bearer token, not a cookie, so allowing any origin doesn't expose sessions. Narrow it for production.
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("SHOPZZY_CORS", "*").split(","),
                   allow_methods=["*"], allow_headers=["*"])
# shortcut: uploads are served from local disk; move to Firebase Storage/S3 when deploying more than one server.
# A route, not a StaticFiles mount: Vercel copies mounted folders to its CDN at build time, before any upload exists.
@app.get("/uploads/{phone}/{name}", include_in_schema=False)
def get_upload(phone: str, name: str):
    data = db.read_image(phone, name)
    if data is None:
        raise HTTPException(404, "Not found")
    return Response(data, media_type=IMAGE_TYPES.get(Path(name).suffix, "application/octet-stream"),
                    headers={"X-Content-Type-Options": "nosniff"})


class OtpSend(BaseModel):
    phone: str = Field(max_length=20)


class OtpVerify(BaseModel):
    phone: str = Field(max_length=20)
    otp: str = Field(pattern=r"^\d{6}$")
    language: str = "en"
    referral_code: str | None = Field(None, max_length=20)


class Reply(BaseModel):
    text: str | None = Field(None, max_length=500)
    chips: list[str] | None = Field(None, max_length=10)


class CreateStore(BaseModel):
    accept_terms: bool


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def phone_or_422(raw: str) -> str:
    phone = rules.normalize_phone(raw)
    if not phone:
        raise HTTPException(422, "Enter a 10-digit Indian mobile number")
    return phone


def session(authorization: str = Header()) -> dict:
    phone = db.phone_for_token(_hash(authorization.removeprefix("Bearer ").strip()))
    if not phone:
        raise HTTPException(401, "Session expired, sign in again")
    found = db.load_session_by_phone(phone)
    return found[0] if found else flow.new_session(phone)


def done(s: dict, turn: dict) -> dict:
    try:
        db.save_session(s)
    except db.StaleSessionError as e:
        raise HTTPException(409, str(e))
    return turn


@app.post("/auth/otp/send")
def otp_send(body: OtpSend):
    try:
        code = shopzzy.send_otp(phone_or_422(body.phone))
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    if not code:
        raise HTTPException(429, "Please wait 30 seconds before asking for a new code")
    # Dev mode only, so reviewers can sign in without SMS. Never set SHOPZZY_DEV in production.
    return {"sent": True, **({"dev_otp": code} if os.environ.get("SHOPZZY_DEV") == "1" else {})}


@app.post("/auth/otp/verify")
def otp_verify(body: OtpVerify):
    phone = phone_or_422(body.phone)
    if not shopzzy.verify_otp(phone, body.otp):
        raise HTTPException(401, "Wrong or expired code")
    found = db.load_session_by_phone(phone)
    s = found[0] if found else flow.new_session(phone, body.language, body.referral_code)
    if body.language in flow.TEXT:
        s["lang"] = body.language
    token = secrets.token_urlsafe(32)
    initial_turn = flow.turn(s)
    db.save_session(s, _hash(token))  # signing in again replaces the old token
    return {"token": token, "turn": initial_turn}


@app.get("/onboarding")
def get_turn(s: dict = Depends(session)):
    turn = flow.turn(s)
    with db._lock:
        if not db.has_seller(s["phone"]):
            done(s, turn)
    return turn


@app.post("/onboarding/reply")
def post_reply(body: Reply, s: dict = Depends(session)):
    if not body.text and not body.chips:
        raise HTTPException(422, "Send text or chips")
    with db._lock:
        return done(s, flow.reply(s, body.model_dump()))


@app.post("/onboarding/edit/{step}")
def post_edit(step: str, s: dict = Depends(session)):
    with db._lock:
        try:
            return done(s, flow.edit(s, step))
        except KeyError:
            raise HTTPException(404, "Unknown step")
        except ValueError:
            raise HTTPException(409, "This answer can't be changed now")


@app.post("/onboarding/uploads/{kind}")
async def post_upload(kind: Literal["logo", "product"], file: UploadFile, s: dict = Depends(session)):
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Image must be 5 MB or smaller")
    ext = next((e for magic, e in IMAGE_MAGIC.items() if data.startswith(magic)), None)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    if not ext:
        raise HTTPException(415, "Upload a JPG, PNG or WebP image")
    name = f"{kind}_{secrets.token_hex(8)}.{ext}"
    with db._lock:
        fresh = db.load_session_by_phone(s["phone"])
        if fresh and int(fresh[0].get("reset_epoch", 0)) > int(s.get("reset_epoch", 0)):
            raise HTTPException(409, "Onboarding session was reset while request was in flight")
        try:
            name = db.save_image(s["phone"], name, data)
        except ValueError:
            raise HTTPException(415, "Upload a JPG, PNG or WebP image")
        try:
            turn = flow.set_upload(s, kind, f"/uploads/{s['phone']}/{name}")
            return done(s, turn)
        except ValueError:
            db.delete_image(s["phone"], name)
            raise HTTPException(409, "Not expecting this upload right now")
        except HTTPException:
            db.delete_image(s["phone"], name)
            raise


@app.post("/onboarding/create-store")
def post_create_store(body: CreateStore, s: dict = Depends(session)):
    with db._lock:
        fresh = db.load_session_by_phone(s["phone"])
        if fresh and int(fresh[0].get("reset_epoch", 0)) > int(s.get("reset_epoch", 0)):
            raise HTTPException(409, "Onboarding session was reset while request was in flight")
        return done(s, flow.create_store(s, body.accept_terms))


@app.post("/onboarding/reset")
def post_reset(s: dict = Depends(session)):
    """Start Over: wipe saved seller fields and images under the phone key
    while preserving the phone key and keeping the seller signed in at step 1."""
    fresh_session = flow.new_session(s["phone"], s.get("lang", "en"))
    fresh_turn = flow.turn(fresh_session)
    db.reset_onboarding(s["phone"], fresh_session)
    return fresh_turn


# The minimal chat UI, served last so it never shadows an API route.
app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "ui", html=True), name="ui")
