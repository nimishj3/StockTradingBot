"""
token_generator.py
Daily Zerodha access token generator.
Run this script before market hours each day to generate a fresh access token.

Usage:
    python token_generator.py
"""

import sys
import webbrowser
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent))

from kiteconnect import KiteConnect
from core.config import Config
from core.logger import get_logger

logger = get_logger("token_generator")


def generate_token():
    """
    Interactive token generation workflow.

    Steps:
    1. Generate login URL
    2. Open browser for user login
    3. Get request token from user
    4. Exchange for access token
    5. Save to .env
    """
    print("\n" + "=" * 55)
    print("  MILLIONAIRE TRADING BOT – Token Generator")
    print("=" * 55)

    if not Config.ZERODHA_API_KEY:
        print("\n❌ ERROR: ZERODHA_API_KEY not set in .env file")
        print("   Please copy .env.example to .env and fill in your credentials.")
        sys.exit(1)

    if not Config.ZERODHA_API_SECRET:
        print("\n❌ ERROR: ZERODHA_API_SECRET not set in .env file")
        sys.exit(1)

    kite = KiteConnect(api_key=Config.ZERODHA_API_KEY)
    login_url = kite.login_url()

    print(f"\n📋 Step 1: Your Zerodha login URL:\n")
    print(f"   {login_url}\n")

    # Try to open browser automatically
    try:
        webbrowser.open(login_url)
        print("✅ Browser opened automatically.")
    except Exception:
        print("⚠️  Could not open browser automatically.")
        print("   Please copy the URL above and open it manually.")

    print("\n📋 Step 2: Log in to Zerodha using the URL above.")
    print("   After login, you will be redirected to a URL like:")
    print("   https://your-redirect-url/?request_token=XXXXXXX&action=login&status=success\n")

    request_token = input("📋 Step 3: Paste the REQUEST TOKEN from the redirected URL: ").strip()

    if not request_token:
        print("\n❌ No request token entered. Exiting.")
        sys.exit(1)

    print(f"\n⏳ Generating access token...")

    try:
        data = kite.generate_session(request_token, api_secret=Config.ZERODHA_API_SECRET)
        access_token = data["access_token"]
        user_name = data.get("user_name", "Unknown")
        user_id = data.get("user_id", "Unknown")

        # Save the token
        Config.update_access_token(access_token)

        print(f"\n✅ Access token generated successfully!")
        print(f"   User: {user_name} ({user_id})")
        print(f"   Token: {access_token[:10]}...{access_token[-5:]}")
        print(f"   Saved to .env file")
        print("\n⚡ You can now run the trading bot:")
        print("   python main.py")
        print("\n" + "=" * 55)

        return access_token

    except Exception as e:
        print(f"\n❌ Failed to generate access token: {e}")
        print("   Please check your API key and secret in .env")
        sys.exit(1)


if __name__ == "__main__":
    generate_token()
