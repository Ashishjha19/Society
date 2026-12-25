"""
Shared validation helpers for routes that build/validate forms manually
(i.e. not through a Flask-WTF FlaskForm, which already gets Email()/Length()
validators for free). Used by admin user-creation routes, bulk import,
and password reset, so the same rules apply everywhere a password or email
is accepted.
"""
import re
from email_validator import validate_email, EmailNotValidError

PASSWORD_MIN_LENGTH = 8


def validate_email_address(email: str):
    """Returns (is_valid: bool, normalized_email_or_error: str)."""
    if not email:
        return False, "Email is required."
    try:
        result = validate_email(email, check_deliverability=False)
        return True, result.normalized
    except EmailNotValidError as e:
        return False, str(e)


def validate_password_strength(password: str):
    """
    Returns (is_valid: bool, error_message_or_None).
    Requires at least 8 characters, with at least one letter and one number
    — a reasonable balance between real security and not frustrating users
    with an overly strict policy.
    """
    if not password or len(password) < PASSWORD_MIN_LENGTH:
        return False, f"Password must be at least {PASSWORD_MIN_LENGTH} characters."
    if not re.search(r"[A-Za-z]", password):
        return False, "Password must include at least one letter."
    if not re.search(r"[0-9]", password):
        return False, "Password must include at least one number."
    return True, None
