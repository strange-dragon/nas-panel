"""Per-user personal profile storage."""
from __future__ import annotations
import datetime, hashlib, json, os, re, tempfile
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent.parent / "data" / "profiles"
DEFAULT: dict[str, Any] = {"date":"1994-8-17","hour":7,"gender":"男","sihua":"feixing","configured":False}
_SIHUA = {"quanshu","feixing","zhongzhou"}

def _path(user_id: str) -> Path:
    if not user_id:
        raise ValueError("authenticated user id is required")
    return BASE / (hashlib.sha256(user_id.encode("utf-8")).hexdigest() + ".json")

def _real_date(value: str) -> bool:
    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", str(value or "").strip())
    if not match:
        return False
    try:
        datetime.date(int(match[1]), int(match[2]), int(match[3]))
        return True
    except ValueError:
        return False

def validate(data: dict) -> tuple[bool, str]:
    if not isinstance(data, dict):
        return False, "配置必须是 JSON 对象"
    if not _real_date(data.get("date")):
        return False, "date 必须是真实存在的公历日（YYYY-M-D）"
    try:
        hour = int(data.get("hour"))
    except (TypeError, ValueError):
        return False, "hour 必须是 0..12 的整数"
    if not 0 <= hour <= 12:
        return False, "hour 必须在 0..12"
    if data.get("gender") not in ("男", "女"):
        return False, "gender 只能是 男 或 女"
    if data.get("sihua") not in _SIHUA:
        return False, "sihua 只能是 " + "/".join(sorted(_SIHUA))
    return True, ""

def load(user_id: str) -> dict[str, Any]:
    try:
        raw = json.loads(_path(user_id).read_text(encoding="utf-8"))
        ok, _ = validate(raw)
        if ok:
            return {**DEFAULT, **raw, "configured":True}
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return dict(DEFAULT)

def save(data: dict, user_id: str) -> dict[str, Any]:
    ok, error = validate(data)
    if not ok:
        raise ValueError(error)
    saved = {"date":str(data["date"]).strip(),"hour":int(data["hour"]),"gender":data["gender"],"sihua":data["sihua"],"configured":True}
    # Only the authenticated profile route may supply the validated selection.
    # Legacy callers changing birth fields keep any existing provider binding.
    if data.get("provider_mode") in {"registered","deployment"}:
        saved["provider_mode"]=data["provider_mode"]
        if data["provider_mode"]=="registered":
            saved["provider_id"]=data["provider_id"]
            saved["provider_revision"]=data["provider_revision"]
        else:
            saved["provider_endpoint_digest"]=data["provider_endpoint_digest"]
    else:
        previous=load(user_id)
        for field in ("provider_mode","provider_id","provider_revision","provider_endpoint_digest"):
            if field in previous:saved[field]=previous[field]
    path = _path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    temporary: Path | None = None
    try:
        # Separate staging files allow concurrent saves without sharing or
        # overwriting partial data. The last completed replacement wins.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".profile-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(saved, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return saved

def reset(user_id: str) -> dict[str, Any]:
    try:
        _path(user_id).unlink(missing_ok=True)
    except OSError:
        pass
    return dict(DEFAULT)
