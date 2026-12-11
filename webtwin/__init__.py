from flask import Flask

from webtwin.config import BASE_DIR, SECRET_KEY
from webtwin.routes import bp


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
    )
    app.secret_key = SECRET_KEY
    app.register_blueprint(bp)
    return app
