from shared.Button import render_button
from login.form.Modal import render_modal


def render_form() -> str:
    return f"{render_modal('Sign in')} {render_button('Continue')}"
