"""Sync existing OAuth material without printing values or exception payloads."""
from pathlib import Path
from dotenv import load_dotenv
from db import Database
from youtube_upload import resolve_credentials


def main():
    load_dotenv(Path(__file__).parents[1] / "dashboard" / ".env.local", override=False)
    db = Database()
    credentials = resolve_credentials(db.get_settings())
    db.client.table("settings").update({"youtube_oauth_json": credentials}).eq("id", 1).execute()
    print("OAuth credentials synced; secret values omitted.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("OAuth sync failed; secret-bearing diagnostics suppressed.")
        raise SystemExit(1)
