from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, BooleanField, SubmitField
from wtforms.validators import DataRequired, Email, Length, EqualTo, ValidationError

from app.validators import validate_password_strength


def strong_password(form, field):
    ok, error = validate_password_strength(field.data or "")
    if not ok:
        raise ValidationError(error)


class LoginForm(FlaskForm):
    society_name = StringField("Society Name", validators=[DataRequired(), Length(max=160)])
    email = StringField("Email", validators=[DataRequired(), Email()])
    password = PasswordField("Password", validators=[DataRequired()])
    remember = BooleanField("Remember me")
    submit = SubmitField("Sign in")


class RegisterForm(FlaskForm):
    """Self-registration for a MEMBER joining an EXISTING society."""
    society_name = StringField("Society Name", validators=[DataRequired(), Length(max=160)])
    name = StringField("Full Name", validators=[DataRequired(), Length(max=120)])
    email = StringField("Email", validators=[DataRequired(), Email()])
    phone = StringField("Phone")
    password = PasswordField("Password", validators=[DataRequired(), strong_password])
    confirm = PasswordField("Confirm Password", validators=[DataRequired(), EqualTo("password")])
    submit = SubmitField("Create account")


class RegisterSocietyForm(FlaskForm):
    """Onboarding flow: create a brand-new Society plus its first Admin
    (who automatically becomes that society's Primary Admin). Requires a
    valid, unused Registration Key issued by a Website Handler — without
    one, no new society can be created."""
    registration_key = StringField("Registration Key", validators=[DataRequired(), Length(max=40)])
    society_name = StringField("Society Name", validators=[DataRequired(), Length(max=160)])
    reg_no = StringField("Registration No. (optional)")
    address = StringField("Address (optional)")
    admin_name = StringField("Your Full Name", validators=[DataRequired(), Length(max=120)])
    email = StringField("Your Email", validators=[DataRequired(), Email()])
    password = PasswordField("Password", validators=[DataRequired(), strong_password])
    confirm = PasswordField("Confirm Password", validators=[DataRequired(), EqualTo("password")])
    submit = SubmitField("Create Society & Admin Account")
