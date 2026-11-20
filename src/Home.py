from shared.Button import render_button


def render_home() -> str:
    return f"Home: {render_button('Open')}"
