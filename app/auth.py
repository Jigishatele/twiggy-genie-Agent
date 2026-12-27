"""Accounts, passwords and tokens."""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from .domain import AppError, Diet, normalize_allergens, resolve_city
from .models import Token, User, new_id, now

SESSION_DAYS = 30
APP_TOKEN_DAYS = 1  # tokens a user creates for Claude, Cursor and other MCP clients

Email = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]
AllergenNames = Annotated[list[Annotated[str, StringConstraints(max_length=40)]], Field(max_length=20)]
Budget = Annotated[int, Field(gt=0, le=100_000)]


class EvalProfile(BaseModel):
    diet: Diet = "nonveg"
    allergens: AllergenNames = []
    city: str = "Bengaluru"
    budget: Budget | None = None


class Profile(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    city: str
    address: Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=200)]
    diet: Diet
    allergens: AllergenNames = []
    budget: Budget | None = None


class Signup(Profile):
    email: Email
    password: Annotated[str, StringConstraints(min_length=8, max_length=200)]


class Login(BaseModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=200)]
    password: Annotated[str, StringConstraints(max_length=200)]


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    return f"{salt}:{hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()}"


def public_profile(user: User) -> dict:
    return {key: getattr(user, key) for key in ("id", "email", "name", "city", "address", "diet", "allergens", "budget")}


def _profile_columns(profile: Profile) -> dict:
    city, lat, lng = resolve_city(profile.city)
    return {
        "name": profile.name, "city": city, "address": profile.address, "lat": lat, "lng": lng,
        "diet": profile.diet, "allergens": normalize_allergens(profile.allergens), "budget": profile.budget,
    }  # fmt: skip


class Auth:
    def __init__(self, sessions: sessionmaker[Session]):
        self.sessions = sessions

    def _create_user(self, profile: Profile, email: str | None, password_hash: str | None) -> str:
        user = User(id=new_id("user"), email=email, password_hash=password_hash, **_profile_columns(profile))
        try:
            with self.sessions.begin() as db:
                db.add(user)
        except IntegrityError:
            raise AppError("EMAIL_TAKEN", "An account with this email already exists.", 409) from None
        return user.id

    def signup(self, form: Signup) -> str:
        return self.issue_token(self._create_user(form, form.email, _hash_password(form.password)))

    def login(self, form: Login) -> str:
        with self.sessions.begin() as db:
            user = db.scalar(select(User).where(User.email == form.email))
        # Hash even when the email is unknown, so response time does not reveal which emails exist.
        stored = user.password_hash if user else f"{'0' * 32}:{'0' * 128}"
        matches = hmac.compare_digest(_hash_password(form.password, stored.split(":")[0]), stored)
        if not (user and matches):
            raise AppError("BAD_CREDENTIALS", "Email or password is incorrect.", 401)
        return self.issue_token(user.id)

    def create_eval_user(self, profile: EvalProfile) -> str:
        city, *_ = resolve_city(profile.city)
        return self.issue_token(self._create_user(Profile(name="Eval User", address=f"City Centre, {city}", **profile.model_dump()), None, None))

    def update_profile(self, user_id: str, profile: Profile) -> User:
        with self.sessions.begin() as db:
            db.execute(update(User).where(User.id == user_id).values(**_profile_columns(profile)))
        return self.user_by_id(user_id)

    def issue_token(self, user_id: str, expires_at: datetime | None = None) -> str:
        token = f"twg_{secrets.token_urlsafe(32)}"
        with self.sessions.begin() as db:
            db.add(Token(token_hash=_sha256(token), user_id=user_id, expires_at=expires_at or now() + timedelta(days=SESSION_DAYS)))
        return token

    def issue_app_token(self, user_id: str, current: str) -> str:
        """Never outlives the token that asked for it, so a leaked one cannot keep renewing itself."""
        with self.sessions.begin() as db:
            current_ends = db.scalar(select(Token.expires_at).where(Token.token_hash == _sha256(current)))
        return self.issue_token(user_id, min(now() + timedelta(days=APP_TOKEN_DAYS), current_ends))

    def revoke_other_tokens(self, user_id: str, current: str) -> None:
        with self.sessions.begin() as db:
            db.execute(delete(Token).where(Token.user_id == user_id, Token.token_hash != _sha256(current)))

    def revoke_token(self, token: str) -> None:
        with self.sessions.begin() as db:
            db.execute(delete(Token).where(Token.token_hash == _sha256(token)))

    def user_for_token(self, token: str | None) -> User:
        with self.sessions.begin() as db:
            user = db.scalar(select(User).join(Token).where(Token.token_hash == _sha256(token or ""), Token.expires_at > now()))
        if not user:
            raise AppError("UNAUTHENTICATED", "Sign in, or send a valid bearer token.", 401)
        return user

    def user_by_id(self, user_id: str) -> User:
        with self.sessions.begin() as db:
            if user := db.get(User, user_id):
                return user
        raise AppError("USER_NOT_FOUND", "No such user.", 404)
