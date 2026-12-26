"""Where this copy is running and which commit it is.

Every host says both in its own words; the rest of the app should not care.
"""
import os

# What people type, and the server it leads to (deploy/cloudflare/_worker.js).
HOME = "https://kos-ai.pages.dev"
SERVER = "https://app--k-os--bysjfqj4xb8r.code.run"


def commit() -> str:
    """Short hash of the running build, or "" when nobody said."""
    for key in ("NF_DEPLOYMENT_SHA", "RENDER_GIT_COMMIT", "GIT_COMMIT"):
        if value := (os.environ.get(key) or "").strip():
            return value[:7]
    return ""


def public_url() -> str:
    """This deployment's public address, for attribution headers and links."""
    url = os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    if not url and (hosts := os.environ.get("NF_HOSTS")):
        url = "https://" + hosts.split(",")[0].strip()
    url = (url or HOME).rstrip("/")
    # The host only knows the live site by its long name; links in emails
    # should carry the short one. Anyone else's copy keeps its own address.
    return HOME if url == SERVER else url
