"""App-wide settings for Authority Resolution (ARF 1.2.0 beta, #1294 author feedback).

Stored in ``app_settings`` next to the shared ADM schema. Admins set them; everyone with
Read-only access to the feature can read them (the resolve result depends on them).

* ``authority_basis_enforcement``: what an expired, not-yet-valid or superseded policy
  reference does to a decision. ``off`` ignores it, ``conditional`` (the default) makes an
  approval conditional on a recorded exception, ``strict`` refuses the decision. Under
  ``strict`` an AR that cites no reference is refused too.
* ``authority_require_three_functions``: activation needs affirmations covering the
  business, technical and governance functions (default true).
* ``authority_dna_max_age_days``: how old a DNA-Coefficient measurement may be before an
  approval becomes conditional on re-measuring (default 90). An AR can set its own.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.repositories.app_settings_repository import AppSettingsRepository

BASIS_OFF = "off"
BASIS_CONDITIONAL = "conditional"
BASIS_STRICT = "strict"
BASIS_MODES = (BASIS_OFF, BASIS_CONDITIONAL, BASIS_STRICT)
DEFAULT_BASIS_MODE = BASIS_CONDITIONAL

SETTING_BASIS_MODE = "authority_basis_enforcement"
SETTING_THREE_FUNCTIONS = "authority_require_three_functions"
SETTING_DNA_MAX_AGE = "authority_dna_max_age_days"
DEFAULT_THREE_FUNCTIONS = True
DEFAULT_DNA_MAX_AGE_DAYS = 90
MAX_DNA_MAX_AGE_DAYS = 3650

_repo = AppSettingsRepository()


class AuthoritySettingInvalidError(CodedValueError):
    """A value the Authority Resolution settings don't accept; ``params.field`` names the setting."""

    code = "invalid_authority_setting"
    http_status = 400


class AuthoritySettingPermissionError(CodedValueError, PermissionError):
    """Only an Admin can change the Authority Resolution settings."""

    code = "authority_settings_admin_only"
    http_status = 403


def _raw(db: Session, key: str) -> Optional[str]:
    value = _repo.get_by_key(db, key)
    text = (value or "").strip()
    return text or None


def basis_mode(db: Session) -> str:
    """The app-wide basis mode, ``conditional`` when unset or unrecognised."""
    value = _raw(db, SETTING_BASIS_MODE)
    return value if value in BASIS_MODES else DEFAULT_BASIS_MODE


def require_three_functions(db: Session) -> bool:
    """Required unless the setting says "false". An unrecognised value keeps the gate on (fails closed, #1827)."""
    value = _raw(db, SETTING_THREE_FUNCTIONS)
    if value is None:
        return DEFAULT_THREE_FUNCTIONS
    return value.strip().lower() != "false"


def dna_max_age_days(db: Session) -> int:
    value = _raw(db, SETTING_DNA_MAX_AGE)
    try:
        return int(value) if value is not None else DEFAULT_DNA_MAX_AGE_DAYS
    except ValueError:
        return DEFAULT_DNA_MAX_AGE_DAYS


def effective(db: Session) -> Dict[str, Any]:
    """The settings the resolve reads, read once: the basis mode, the DNA maximum age, three functions."""
    return {
        "basis_mode": basis_mode(db),
        "dna_max_age_days": dna_max_age_days(db),
        "three_functions": require_three_functions(db),
    }


def snapshot(db: Session) -> Dict[str, Any]:
    """The settings as they are in effect, for the Settings page and the API."""
    return {
        "authority_basis_enforcement": basis_mode(db),
        "authority_require_three_functions": require_three_functions(db),
        "authority_dna_max_age_days": dna_max_age_days(db),
        "defaults": {
            "authority_basis_enforcement": DEFAULT_BASIS_MODE,
            "authority_require_three_functions": DEFAULT_THREE_FUNCTIONS,
            "authority_dna_max_age_days": DEFAULT_DNA_MAX_AGE_DAYS,
        },
        "basis_modes": list(BASIS_MODES),
    }


def update(
    db: Session, *, caller_is_admin: bool,
    basis_mode_value: Optional[str] = None,
    three_functions: Optional[bool] = None,
    dna_max_age: Optional[int] = None,
) -> Dict[str, Any]:
    """Set the settings that are passed (None leaves one as it is). Admin only."""
    if not caller_is_admin:
        raise AuthoritySettingPermissionError("Only an Admin can change the Authority Resolution settings.")
    if basis_mode_value is not None:
        if basis_mode_value not in BASIS_MODES:
            raise AuthoritySettingInvalidError(
                f"The basis enforcement must be one of {', '.join(BASIS_MODES)}.",
                field=SETTING_BASIS_MODE, value=basis_mode_value,
            )
        _repo.set(db, SETTING_BASIS_MODE, basis_mode_value)
    if three_functions is not None:
        _repo.set(db, SETTING_THREE_FUNCTIONS, "true" if three_functions else "false")
    if dna_max_age is not None:
        if not 1 <= int(dna_max_age) <= MAX_DNA_MAX_AGE_DAYS:
            raise AuthoritySettingInvalidError(
                f"The DNA maximum age must be between 1 and {MAX_DNA_MAX_AGE_DAYS} days.",
                field=SETTING_DNA_MAX_AGE, value=dna_max_age,
            )
        _repo.set(db, SETTING_DNA_MAX_AGE, str(int(dna_max_age)))
    return snapshot(db)
