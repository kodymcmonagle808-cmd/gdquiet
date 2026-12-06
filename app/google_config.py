"""Google sign-in settings for Tracker (Google Sheets).

Left empty in the repository. The release workflow fills these in from the
GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET GitHub secrets before building. They
belong to a "Desktop app" OAuth client: Google doesn't treat an installed app's
secret as secret (the sign-in itself is protected with PKCE).

For local development, set GDQUIET_GOOGLE_CLIENT_ID and GDQUIET_GOOGLE_CLIENT_SECRET
environment variables instead of editing this file.
"""

GOOGLE_CLIENT_ID = ""
GOOGLE_CLIENT_SECRET = ""
