"""Download the local transcription model before a request needs it.

`transcription.get_model` fetches the weights on first use, which in production
means the first operator who speaks waits for a download inside a request and
the sweep's first pass pays it too. The release runs this once so the weights
live in the image's writable cache (`/home/appuser/.cache`, already mounted for
the embedder) before any traffic arrives.

It prints the model name it prepared, so a release log proves which weights the
deployed container actually holds.
"""

from __future__ import annotations

import argparse

from app.db import SessionLocal
from app.services.settings import get_transcription_model
from app.services.transcription import get_model


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=None, help="Model name; defaults to the configured transcription.model")
    args = parser.parse_args(argv)
    model_name = args.model
    if model_name is None:
        with SessionLocal() as session:
            model_name = get_transcription_model(session)
    get_model(model_name)
    print(f"transcription model ready: {model_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
