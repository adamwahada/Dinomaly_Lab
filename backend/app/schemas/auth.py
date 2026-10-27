"""Request shapes for sign-in, own account, and account administration."""

from __future__ import annotations

from pydantic import BaseModel


def _text(payload: dict, key: str) -> str:
    value = payload.get(key)
    return "" if value is None else str(value)


def _optional_bool(payload: dict, key: str) -> bool | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false.")
    return value


class LoginRequest(BaseModel):
    email: str
    password: str
    remember: bool

    @classmethod
    def from_payload(cls, payload: dict) -> "LoginRequest":
        # "username" is still accepted from a page loaded before the update.
        return cls(email=_text(payload, "email") or _text(payload, "username"),
                   password=_text(payload, "password"), remember=payload.get("remember", True) is not False)


class PasswordChange(BaseModel):
    current: str
    new: str
    confirm: str

    @classmethod
    def from_payload(cls, payload: dict) -> "PasswordChange":
        return cls(current=_text(payload, "currentPassword"), new=_text(payload, "newPassword"),
                   confirm=_text(payload, "confirmPassword"))


class NewUser(BaseModel):
    email: str
    password: str
    name: str
    isAdmin: bool  # noqa: N815 - API field name

    @classmethod
    def from_payload(cls, payload: dict) -> "NewUser":
        return cls(email=_text(payload, "email"), password=_text(payload, "password"),
                   name=_text(payload, "name"), isAdmin=payload.get("isAdmin") is True)


class UserPatch(BaseModel):
    email: str | None
    name: str | None
    isActive: bool | None  # noqa: N815
    isAdmin: bool | None  # noqa: N815

    @classmethod
    def from_payload(cls, payload: dict) -> "UserPatch":
        return cls(email=payload.get("email") if isinstance(payload.get("email"), str) else None,
                   name=payload.get("name") if isinstance(payload.get("name"), str) else None,
                   isActive=_optional_bool(payload, "isActive"), isAdmin=_optional_bool(payload, "isAdmin"))


class SettingsPatch(BaseModel):
    userCreationEnabled: bool | None  # noqa: N815

    @classmethod
    def from_payload(cls, payload: dict) -> "SettingsPatch":
        return cls(userCreationEnabled=_optional_bool(payload, "userCreationEnabled"))
