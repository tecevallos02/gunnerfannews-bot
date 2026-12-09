"""
X (Twitter) login for the bot, using OAuth 2.0.

- Access tokens last only 2 hours.
- A refresh token lets us get a new access token without you logging in again.
- X gives a NEW refresh token every time we refresh, so we save it each time.

Tokens are stored in x_tokens.json (private - never share or commit it).
Client ID and Client Secret come from .env (X_CLIENT_ID / X_CLIENT_SECRET).
"""

import json
import os
import time

import requests
import tweepy
from dotenv import load_dotenv

load_dotenv()

TOKENS_FILE = "x_tokens.json"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
REDIRECT_URI = "http://localhost:3000/callback"  # must match the Callback URI in the X app settings
SCOPES = ["tweet.read", "tweet.write", "users.read", "offline.access"]  # offline.access = refresh token
EXPECTED_HANDLE = "GunnerFanNews"


def client_credentials() -> tuple[str, str]:
    cid, secret = os.getenv("X_CLIENT_ID", ""), os.getenv("X_CLIENT_SECRET", "")
    if not cid or not secret or cid.startswith("paste-") or secret.startswith("paste-"):
        raise SystemExit("Put X_CLIENT_ID and X_CLIENT_SECRET into .env first.")
    return cid, secret


def save_tokens(token: dict) -> None:
    data = {
        "access_token": token["access_token"],
        "refresh_token": token["refresh_token"],
        "expires_at": token.get("expires_at") or time.time() + token.get("expires_in", 7200),
    }
    with open(TOKENS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


REFRESHED_MARKER = "x_tokens.refreshed"  # tells the GitHub workflow to save the new tokens


def load_tokens() -> dict:
    # In the cloud (GitHub Actions) there's no file at first: the tokens come from a secret.
    if not os.path.exists(TOKENS_FILE) and os.getenv("X_TOKENS_JSON"):
        with open(TOKENS_FILE, "w", encoding="utf-8") as f:
            f.write(os.environ["X_TOKENS_JSON"])
    try:
        with open(TOKENS_FILE, encoding="utf-8-sig") as f:  # utf-8-sig: tolerate a BOM`n            return json.load(f)
    except FileNotFoundError:
        raise SystemExit("Not connected to X yet - run x_auth.py first.")


def refresh() -> dict:
    """Swap the refresh token for a fresh access token (and a new refresh token)."""
    cid, secret = client_credentials()
    tokens = load_tokens()
    r = requests.post(
        TOKEN_URL,
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": cid},
        auth=(cid, secret),
        timeout=30,
    )
    if r.status_code != 200:
        raise SystemExit(f"Couldn't refresh the X login ({r.status_code}): {r.text}\nRun x_auth.py again.")
    new = r.json()
    save_tokens(new)
    # X just invalidated the old refresh token, so the new one MUST be saved somewhere lasting.
    # Locally that's x_tokens.json; in GitHub Actions the workflow sees this marker and
    # updates the X_TOKENS_JSON secret.
    open(REFRESHED_MARKER, "w").close()
    return load_tokens()


def get_client() -> tweepy.Client:
    """A client that posts as the fan account. Refreshes the token if it's about to expire.

    With OAuth 2.0 user tokens, calls must pass user_auth=False (tweepy quirk).
    """
    tokens = load_tokens()
    if time.time() > tokens["expires_at"] - 300:  # expired or <5 min left
        tokens = refresh()
    return tweepy.Client(bearer_token=tokens["access_token"])
