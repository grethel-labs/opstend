"""Answers on port 8080 with what it is: built from source by OpsTend."""

from flask import Flask

app = Flask(__name__)


@app.get("/")
def index() -> str:
    return "built from source by OpsTend\n"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)  # noqa: S104 - inside its container
