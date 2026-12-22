from login.Form import render_form


def render_login() -> str:
    return f"Login: {render_form()}"
