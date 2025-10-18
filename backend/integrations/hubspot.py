import os
import json
import base64
import secrets
import asyncio
from urllib.parse import quote
from fastapi.responses import HTMLResponse
from settings import settings
import httpx
from fastapi import Request, HTTPException
from integrations.integration_item import IntegrationItem

from redis_client import add_key_value_redis, get_value_redis, delete_key_redis
from jose import jwt
from datetime import datetime, timedelta
from fastapi import Response

# Read credentials from env (set these in your .env or environment)
CLIENT_ID = settings.HUBSPOT_CLIENT_ID
CLIENT_SECRET = settings.HUBSPOT_CLIENT_SECRET
REDIRECT_URI = settings.HUBSPOT_REDIRECT_URI

# HubSpot scopes (adjust as needed)
SCOPE = os.environ.get(
    "HUBSPOT_SCOPE",
    "crm.objects.companies.write%20crm.objects.companies.read%20crm.objects.contacts.read%20crm.objects.contacts.write",
)

AUTH_BASE = "https://app.hubspot.com/oauth/authorize"
TOKEN_URL = "https://api.hubapi.com/oauth/v1/token"
encoded_client_id_secret = base64.b64encode(f'{CLIENT_ID}:{CLIENT_SECRET}'.encode()).decode()

async def authorize_hubspot(user_id, org_id):
    """
    Build HubSpot authorization URL, store state in redis and return url.
    """
    print("Authorizing HubSpot for user:", user_id, "org:", org_id)
    state_data = {
        "state": secrets.token_urlsafe(32),
        "user_id": user_id,
        "org_id": org_id,
    }
    encoded_state = base64.urlsafe_b64encode(
        json.dumps(state_data).encode("utf-8")
    ).decode("utf-8")

    auth_url = (
        f"{AUTH_BASE}"
        f"?client_id={quote(CLIENT_ID)}"
        f"&redirect_uri={quote(REDIRECT_URI)}"
        f"&scope={SCOPE}"
        f"&state={quote(encoded_state)}"
    )
    print("State Data:", state_data)
    # persist state for verification (short TTL)
    await add_key_value_redis(
        f"hubspot_state:{org_id}:{user_id}", json.dumps(state_data), expire=600
    )
    print("Auth URL:", auth_url)
    return auth_url

async def oauth2callback_hubspot(request: Request):
    """
    Exchange code for tokens, validate state, store tokens in redis.
    """
    if request.query_params.get("error"):
        raise HTTPException(
            status_code=400, detail=request.query_params.get("error_description")
        )

    code = request.query_params.get("code")
    encoded_state = request.query_params.get("state")
    print("OAuth2 Callback received. Code:", code, "State:", encoded_state)
    if not code or not encoded_state:
        raise HTTPException(status_code=400, detail="Missing code or state.")

    try:
        state_data = json.loads(
            base64.urlsafe_b64decode(encoded_state.encode("utf-8")).decode("utf-8")
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid state encoding.")

    original_state = state_data.get("state")
    user_id = state_data.get("user_id")
    org_id = state_data.get("org_id")

    saved_state, code_verifier = await asyncio.gather(
        get_value_redis(f'hubspot_state:{org_id}:{user_id}'),
        get_value_redis(f'hubspot_verifier:{org_id}:{user_id}'),
    )

    if not saved_state or original_state != json.loads(saved_state).get('state'):
        raise HTTPException(status_code=400, detail='State does not match.')

    # Exchange code for tokens
    async with httpx.AsyncClient() as client:
        response, _, _ = await asyncio.gather(
            client.post(
                TOKEN_URL,
                data={
                    'grant_type': 'authorization_code',
                    'code': code,
                    'client_id': CLIENT_ID,
                    'client_secret': CLIENT_SECRET,
                    'redirect_uri': REDIRECT_URI,
                    
                    #'code_verifier': code_verifier.decode('utf-8'),
                },
                headers={
                    #'Authorization': f'Basic {encoded_client_id_secret}',
                    'Content-Type': 'application/x-www-form-urlencoded',
                }
            ),
            delete_key_redis(f'hubspot_state:{org_id}:{user_id}'),
            delete_key_redis(f'hubspot_verifier:{org_id}:{user_id}'),
        )

    if response.status_code != 200:
        raise HTTPException(
            status_code=500, detail=f"Token exchange failed: {response.status_code} {response.text}"
        )

    token_data = response.json()

    # store tokens; use access token expiry if provided
    expires_in = token_data.get("expires_in")
    await add_key_value_redis(
        f"hubspot_tokens:{org_id}:{user_id}", json.dumps(token_data), expire=expires_in
    )

    close_window_script = """
    <html>
        <script>
            window.close();
        </script>
    </html>
    """
    return HTMLResponse(content=close_window_script)


async def get_hubspot_credentials(user_id, org_id):
    """
    Retrieve stored HubSpot tokens from redis, return dict or None.
    """
    raw = await get_value_redis(f"hubspot_tokens:{org_id}:{user_id}")
    if not raw:
        return None
    
    # Create JWT token with credentials and set it in user cookie
    credentials = json.loads(raw)
    
    # Create JWT payload
    jwt_payload = {
        "user_id": user_id,
        "org_id": org_id,
        "provider": "hubspot",
        "exp": datetime.utcnow() + timedelta(days=7)  # Token expires in 7 days
    }
    
    # Generate JWT token (use a secure SECRET_KEY from settings)
    token = jwt.encode(jwt_payload, settings.SECRET_KEY, algorithm="HS256")
    # Set the JWT token in a cookie
    response = Response(content=json.dumps({"message": "Authentication token set in cookie"}), media_type="application/json")
    response.set_cookie(key="hubspot_jwt", value=token, httponly=True, secure=False)
    return response

async def create_integration_item_metadata_object(response_json):
    """
    Minimal metadata object builder for HubSpot integration.
    Adjust keys/structure to match your IntegrationItem model if needed.
    """
    integration_item_metadata = IntegrationItem(
        id=response_json.get('id', None),
        name=response_json.get('properties', {}).get('name', None),
        creation_time=response_json.get('created_at', None),
        last_modified_time=response_json.get('updated_at', None),
        type='Company Info',
    )

    return integration_item_metadata

async def get_items_hubspot(request: Request):

    # Prefer FastAPI's cookie parsing to get the hubspot JWT when multiple cookies exist
    jwt_token = request.cookies.get("hubspot_jwt")
    if not jwt_token:
        # Fallback: parse Cookie header manually
        cookie_header = request.headers.get("cookie", "")
        jwt_token = None
        for kv in cookie_header.split(";"):
            if not kv.strip():
                continue
            try:
                k, v = kv.strip().split("=", 1)
            except ValueError:
                continue
            if k == "hubspot_jwt":
                jwt_token = v
                break
    if not jwt_token:
         raise HTTPException(status_code=401, detail="Unauthorized: JWT token missing")
    # Decode the JWT token to retrieve user_id and org_id
    payload = jwt.decode(jwt_token, settings.SECRET_KEY, algorithms=["HS256"])
    user_id = payload.get("user_id")
    org_id = payload.get("org_id")
    provider = payload.get("provider")

    if provider != "hubspot" or not user_id or not org_id:
            return []

    stored = await get_value_redis(f"hubspot_tokens:{org_id}:{user_id}")
    if not stored:
        raise HTTPException(status_code=401, detail="Unauthorized: HubSpot tokens missing")
    credentials = json.loads(stored)
    if not credentials or "access_token" not in credentials:
        raise HTTPException(status_code=401, detail="Unauthorized: HubSpot access token missing")

    access_token = credentials["access_token"]
    async with httpx.AsyncClient() as client:
        # Example endpoint to get basic OAuth app info - replace with desired API call
        resp = await client.get(
            "https://api.hubapi.com/crm/v3/objects/companies",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=20,
        )
    print("HubSpot API response status:", resp.status_code)
    if resp.status_code != 200:
        return []
    list_of_integration_item_metadata = []
    for item in resp.json().get("results", []):
        integration_item = await create_integration_item_metadata_object(item)
        list_of_integration_item_metadata.append(integration_item)

    print(f'list_of_integration_item_metadata: {list_of_integration_item_metadata}')
    return list_of_integration_item_metadata
