"""
One-time setup: let this app post as @GunnerFanNews (OAuth 2.0).

  1. Make sure your browser is logged into X as @GunnerFanNews.
  2. Run this script. It opens X's authorize page in your browser.
  3. Click "Authorize app". X sends your browser back to http://localhost:3000/callback,
     where this script is listening, and it saves the tokens to x_tokens.json.

You only do this once. After that the bot refreshes its login by itself.

Run in YOUR terminal:  .\\.venv\\Scripts\\python.exe x_auth.py
"""

import os
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import tweepy

from x_tokens import EXPECTED_HANDLE, REDIRECT_URI, SCOPES, client_credentials, get_client, save_tokens

# The callback is plain http on localhost (your own computer), which the OAuth library
# normally refuses. This only affects this one-time login on your machine.
os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"


def wait_for_callback() -> str:
    """Run a tiny web server on localhost:3000 until X redirects the browser back to it."""
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if not self.path.startswith("/callback"):
                self.send_response(404)
                self.end_headers()
                return
            result["url"] = "http://localhost:3000" + self.path
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Done! You can close this tab and go back to the terminal.</h2>")

        def log_message(self, *args):  # keep the terminal quiet
            pass

    server = HTTPServer(("localhost", 3000), Handler)
    while "url" not in result:
        server.handle_request()
    server.server_close()
    return result["url"]


def main():
    cid, secret = client_credentials()
    handler = tweepy.OAuth2UserHandler(
        client_id=cid, client_secret=secret, redirect_uri=REDIRECT_URI, scope=SCOPES,
    )
    url = handler.get_authorization_url()

    print(f"\nMake sure your browser is logged into X as @{EXPECTED_HANDLE} (not your personal account).")
    print("Opening the authorize page... If it doesn't open, paste this link into your browser:\n")
    print("  " + url + "\n")
    webbrowser.open(url)
    print("Waiting for you to click 'Authorize app'...")

    callback_url = wait_for_callback()
    if "error=" in callback_url:
        raise SystemExit(f"X returned an error: {callback_url}")

    token = handler.fetch_token(callback_url)
    save_tokens(token)

    me = get_client().get_me(user_auth=False).data
    print(f"\nConnected as @{me.username}")
    if me.username.lower() != EXPECTED_HANDLE.lower():
        os.remove("x_tokens.json")
        raise SystemExit(f"That's not @{EXPECTED_HANDLE}! Tokens deleted. Log into the fan account and run again.")
    print("Saved to x_tokens.json. You're ready to post.")


if __name__ == "__main__":
    main()
