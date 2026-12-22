"""Gensh — standalone cloud API (Vercel Python function entry).

The static app (web/) is served by Vercel's CDN; every /api/* call lands here.
The catalogue is read from the GitHub-hosted split shards (gensh/db.py cloud
backend); writes (watch progress, breaker state, stream cache) go to a
per-instance overlay DB in /tmp.  No local PC, no tunnel needed.
"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Force the cloud backend on Vercel (or when explicitly requested).
if os.environ.get("VERCEL") or os.environ.get("GENSH_CLOUD") == "1":
    os.environ["GENSH_CLOUD"] = "1"

from app import app  # noqa: E402,F401
