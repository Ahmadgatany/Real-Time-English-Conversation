"""Start the backend with temporary IELTS-only timing diagnostics enabled."""

import logging

import uvicorn

from scripts.ielts_perf_instrumentation import install

logging.basicConfig(level=logging.INFO)
install()
uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False)

