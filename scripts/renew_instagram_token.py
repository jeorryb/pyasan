#!/usr/bin/env python3
"""
Instagram Token Renewal Script

Automatically checks Instagram access token expiry and renews it if needed.
Designed to run in GitHub Actions with automatic secret updates.
"""

import os
import sys
import json
import requests
import logging
import base64
from datetime import datetime, timedelta
from pathlib import Path
from nacl import encoding, public

# Add the pyasan package to the path
sys.path.insert(0, str(Path(__file__).parent.parent))

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('token_renewal.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Fail the job (sending a notification) when data access ends within this many days
DATA_ACCESS_WARNING_DAYS = 7


def check_token_expiry(access_token: str) -> dict:
    """Check when the current token expires."""
    try:
        url = f"https://graph.facebook.com/v18.0/debug_token"
        params = {
            "input_token": access_token,
            "access_token": access_token
        }

        response = requests.get(url, params=params, timeout=30)

        # A 400/401 from debug_token means the token is already expired/invalid
        if response.status_code in (400, 401):
            logger.error("❌ Token is already EXPIRED — cannot be renewed via API")
            return {"needs_renewal": False, "already_expired": True}

        response.raise_for_status()

        data = response.json().get("data", {})

        if data.get("is_valid") is False:
            logger.error("❌ Token is invalid — cannot be renewed via API")
            return {"needs_renewal": False, "already_expired": True}

        expires_at = data.get("expires_at")
        data_access_expires_at = data.get("data_access_expires_at")

        if expires_at == 0:
            # Page tokens derived from a long-lived user token never expire
            logger.info("🔍 Token never expires (page token) — no renewal needed")
            return {"needs_renewal": False, "already_expired": False, "never_expires": True,
                    "data_access_expires_at": data_access_expires_at}

        if expires_at:
            expiry_date = datetime.fromtimestamp(expires_at)
            days_remaining = (expiry_date - datetime.now()).days

            logger.info(f"🔍 Current token expires: {expiry_date.strftime('%B %d, %Y at %I:%M %p')}")
            logger.info(f"⏰ Days remaining: {days_remaining}")

            return {
                "expires_at": expires_at,
                "expiry_date": expiry_date,
                "days_remaining": days_remaining,
                "needs_renewal": days_remaining <= 30,  # Renew if 30 days or less
                "already_expired": False,
                "data_access_expires_at": data_access_expires_at,
            }
        else:
            logger.error("❌ Could not determine token expiry")
            return {"needs_renewal": True}  # Assume needs renewal if can't check

    except Exception as e:
        logger.error(f"❌ Error checking token expiry: {e}")
        return {"needs_renewal": True}  # Assume needs renewal on error


def require_data_access(token_info: dict) -> None:
    """Exit non-zero if the token's data access has ended or is about to.

    Meta ends data access about 90 days after the user last authorized the app,
    even for page tokens that never expire. Only the user can extend it.
    """
    deadline = token_info.get("data_access_expires_at")
    if not deadline:
        return

    expiry_date = datetime.fromtimestamp(deadline)
    days_remaining = (expiry_date - datetime.now()).days
    logger.info(f"⏰ Data access expires: {expiry_date} ({days_remaining} days remaining)")

    if days_remaining > DATA_ACCESS_WARNING_DAYS:
        return

    repo = os.getenv("GITHUB_REPOSITORY", "your-repo")
    print(f"::error::Instagram token re-bootstrap needed: data access expires {expiry_date}")
    print("::error::This cannot be renewed automatically. Paste a fresh short-lived token from")
    print("::error::  https://developers.facebook.com/tools/explorer/ into")
    print(f"::error::  https://github.com/{repo}/actions/workflows/bootstrap-instagram-token.yml")
    sys.exit(1)


def renew_access_token(app_id: str, app_secret: str, current_token: str) -> str:
    """Renew the Instagram access token.

    Uses fb_exchange_token to exchange the current long-lived token for a fresh
    60-day long-lived token. Requires app_id and app_secret.
    """
    try:
        logger.info("🔄 Attempting to renew access token...")

        url = "https://graph.facebook.com/v18.0/oauth/access_token"
        params = {
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": current_token
        }

        response = requests.get(url, params=params, timeout=30)
        response.raise_for_status()

        data = response.json()
        new_token = data.get("access_token")
        expires_in = data.get("expires_in", 0)

        if new_token:
            days_valid = expires_in // 86400  # Convert seconds to days
            logger.info(f"✅ Successfully renewed token!")
            logger.info(f"⏰ New token valid for: {days_valid} days")
            return new_token
        else:
            logger.error("❌ No access token in renewal response")
            logger.error(f"❌ Response: {data}")
            return None
            
    except requests.exceptions.HTTPError as e:
        logger.error(f"❌ HTTP Error renewing token: {e}")
        if e.response:
            try:
                error_data = e.response.json()
                logger.error(f"❌ API Error Details: {error_data}")
            except:
                logger.error(f"❌ Response: {e.response.text}")
        return None
    except Exception as e:
        logger.error(f"❌ Error renewing token: {e}")
        return None


def encrypt_secret_for_github(public_key_data: str, secret_value: str) -> str:
    """Encrypt a secret value using GitHub's public key (libsodium sealed box)."""
    try:
        public_key = public.PublicKey(public_key_data.encode("utf-8"), encoding.Base64Encoder())
        sealed_box = public.SealedBox(public_key)
        encrypted = sealed_box.encrypt(secret_value.encode("utf-8"))
        return base64.b64encode(encrypted).decode("utf-8")
    except Exception as e:
        logger.error(f"❌ Error encrypting secret: {e}")
        raise


def get_github_public_key(repo_owner: str, repo_name: str, github_token: str) -> tuple:
    """Get the repository's public key for secret encryption."""
    try:
        url = f"https://api.github.com/repos/{repo_owner}/{repo_name}/actions/secrets/public-key"
        headers = {
            "Authorization": f"token {github_token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "PyASAN-Token-Renewal/1.0"
        }
        
        response = requests.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        
        data = response.json()
        return data["key"], data["key_id"]
        
    except Exception as e:
        logger.error(f"❌ Error getting GitHub public key: {e}")
        raise


def update_github_secret_api(repo_owner: str, repo_name: str, secret_name: str, 
                            secret_value: str, github_token: str) -> bool:
    """Update a GitHub repository secret via API."""
    try:
        logger.info(f"🔐 Updating GitHub secret: {secret_name}")
        
        # Get the repository's public key
        logger.info("📡 Getting repository public key...")
        public_key, key_id = get_github_public_key(repo_owner, repo_name, github_token)
        
        # Encrypt the secret value
        logger.info("🔒 Encrypting secret value...")
        encrypted_value = encrypt_secret_for_github(public_key, secret_value)
        
        # Update the secret
        logger.info("📤 Updating repository secret...")
        url = f"https://api.github.com/repos/{repo_owner}/{repo_name}/actions/secrets/{secret_name}"
        headers = {
            "Authorization": f"token {github_token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "PyASAN-Token-Renewal/1.0"
        }
        
        payload = {
            "encrypted_value": encrypted_value,
            "key_id": key_id
        }
        
        response = requests.put(url, headers=headers, json=payload, timeout=30)
        response.raise_for_status()
        
        if response.status_code in [201, 204]:
            logger.info("✅ GitHub secret updated successfully!")
            return True
        else:
            logger.error(f"❌ Unexpected response code: {response.status_code}")
            return False

    except requests.exceptions.HTTPError as e:
        status = e.response.status_code if e.response is not None else None
        if status == 401:
            logger.error("❌ GitHub API returned 401 — RENEWAL_PAT has expired or is invalid")
            logger.error("💡 Fix: Go to GitHub → Settings → Developer settings → Personal access tokens")
            logger.error("💡       Regenerate the PAT with 'Secrets: Read and write' on this repo,")
            logger.error("💡       then update the RENEWAL_PAT repository secret.")
        elif status == 403:
            logger.error("❌ GitHub API returned 403 — RENEWAL_PAT lacks 'Secrets: Read and write' permission")
            logger.error("💡 Fix: Regenerate the PAT and ensure it has Secrets write access on this repo.")
        else:
            logger.error(f"❌ HTTP error updating GitHub secret: {e}")
        return False
    except Exception as e:
        logger.error(f"❌ Error updating GitHub secret via API: {e}")
        return False


def update_github_secret(new_token: str) -> bool:
    """Update GitHub secret with new token."""
    try:
        # Mask the token for security - only show first/last few characters
        masked_token = f"{new_token[:8]}...{new_token[-8:]}" if len(new_token) > 16 else "***MASKED***"
        
        logger.info("📝 UPDATING GITHUB SECRET WITH NEW TOKEN:")
        logger.info("=" * 50)
        logger.info("Secret name: INSTAGRAM_ACCESS_TOKEN")
        logger.info(f"Token preview: {masked_token}")
        logger.info("Token length: {} characters".format(len(new_token)))
        logger.info("=" * 50)
        
        # Try automatic update via GitHub API
        github_token = os.getenv("GITHUB_TOKEN")
        github_repository = os.getenv("GITHUB_REPOSITORY")  # format: "owner/repo"
        
        if github_token and github_repository:
            logger.info("🤖 Attempting automatic GitHub secret update...")
            
            # Parse repository owner and name
            repo_parts = github_repository.split("/")
            if len(repo_parts) == 2:
                repo_owner, repo_name = repo_parts
                
                # Update the secret via API
                success = update_github_secret_api(
                    repo_owner, repo_name, "INSTAGRAM_ACCESS_TOKEN", 
                    new_token, github_token
                )
                
                if success:
                    logger.info("🎉 GitHub secret automatically updated!")
                    logger.info("🔒 Full token securely encrypted and stored")
                    return True
                else:
                    logger.warning("⚠️  Automatic update failed, falling back to manual process")
            else:
                logger.warning(f"⚠️  Invalid GITHUB_REPOSITORY format: {github_repository}")
        else:
            if not github_token:
                logger.info("ℹ️  GITHUB_TOKEN not available - running locally or token not provided")
            elif not github_repository:
                logger.info("ℹ️  GITHUB_REPOSITORY not available - not running in GitHub Actions")
            else:
                logger.info("ℹ️  GitHub API credentials available but automatic update may require admin permissions")
        
        # Auto-update failed. Do NOT log the token — workflow logs are visible
        # to anyone with repo read access. Discard this token; the next run
        # will mint a fresh one once the auto-update path is fixed.
        logger.error("❌ MANUAL UPDATE REQUIRED: automatic secret rotation failed")
        logger.error("💡 The newly-issued token has been discarded (NOT logged) for security")
        logger.error("💡 Fix the auto-update path, then re-trigger this workflow:")
        logger.error("   - Verify RENEWAL_PAT exists and is a fine-grained PAT")
        logger.error("   - Resource owner = your account, repo access = this repo only")
        logger.error("   - Repository permissions → Secrets: Read and write")
        logger.error("💡 If you need to recover a token out-of-band, run")
        logger.error("   scripts/get_new_long_lived_token.py locally with a fresh short-lived token")
        return False
        
    except Exception as e:
        logger.error(f"❌ Error updating GitHub secret: {e}")
        return False


def main():
    """Main renewal process."""
    logger.info("🚀 Starting Instagram token renewal check...")
    
    # Get environment variables
    current_token = os.getenv("INSTAGRAM_ACCESS_TOKEN")
    app_id = os.getenv("FACEBOOK_APP_ID", "1914060772854547")  # Default to your app ID
    app_secret = os.getenv("FACEBOOK_APP_SECRET")
    
    if not current_token:
        logger.error("❌ INSTAGRAM_ACCESS_TOKEN not found in environment")
        sys.exit(1)
    
    if not app_secret:
        logger.error("❌ FACEBOOK_APP_SECRET not found in environment")
        logger.info("💡 Add FACEBOOK_APP_SECRET to your GitHub secrets or set it locally")
        sys.exit(1)

    # Check if token needs renewal
    token_info = check_token_expiry(current_token)

    if token_info.get("already_expired"):
        github_repository = os.getenv("GITHUB_REPOSITORY", "your-repo")
        bootstrap_url = f"https://github.com/{github_repository}/actions/workflows/bootstrap-instagram-token.yml"
        logger.error("❌ TOKEN IS ALREADY EXPIRED — automatic renewal is not possible")
        logger.error("💡 An expired token cannot be exchanged via the Facebook API.")
        logger.error(f"💡 Use the bootstrap workflow to mint a fresh token:")
        logger.error(f"💡   {bootstrap_url}")
        logger.error("💡   → Run workflow → paste a fresh short-lived token from")
        logger.error("💡     https://developers.facebook.com/tools/explorer/")
        sys.exit(1)

    if token_info.get("never_expires"):
        logger.info("✅ Token is a non-expiring page token - no renewal needed")
        require_data_access(token_info)
        return

    if not token_info.get("needs_renewal", False):
        days_remaining = token_info.get("days_remaining", 0)
        logger.info(f"✅ Token is still valid for {days_remaining} days - no renewal needed")
        require_data_access(token_info)
        return

    # Renew the token
    new_token = renew_access_token(app_id, app_secret, current_token)
    
    if new_token:
        # Verify the new token works
        logger.info("🧪 Testing new token...")
        new_token_info = check_token_expiry(new_token)
        
        if new_token_info.get("days_remaining", 0) > 0:
            logger.info("✅ New token verified and working!")

            if not update_github_secret(new_token):
                sys.exit(1)

            logger.info("🎉 Token renewal completed successfully!")
            require_data_access(new_token_info)
        else:
            logger.error("❌ New token verification failed")
            sys.exit(1)
    else:
        logger.error("❌ Token renewal failed")
        sys.exit(1)


if __name__ == "__main__":
    main()
