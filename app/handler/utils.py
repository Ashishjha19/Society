from functools import wraps
from flask import abort
from flask_login import current_user
from app.models import WebsiteHandler


def handler_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated or not isinstance(current_user, WebsiteHandler):
            abort(403)
        return f(*args, **kwargs)
    return wrapped
