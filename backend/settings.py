# settings.py
import os
from dotenv import load_dotenv
from pydantic import BaseSettings

load_dotenv()

# class Settings(BaseSettings):
#     CLIENT_ID = os.environ.get("HUBSPOT_CLIENT_ID", "")
#     CLIENT_SECRET = os.environ.get("HUBSPOT_CLIENT_SECRET", "")
#     HUBSPOT_REDIRECT_URI = os.environ.get(
#         "HUBSPOT_REDIRECT_URI", "http://localhost:8000/integrations/hubspot/oauth2callback"
#     )

#     class Config:
#         env_file = ".env"
class Settings(BaseSettings):
    HUBSPOT_CLIENT_ID: str
    HUBSPOT_CLIENT_SECRET: str
    HUBSPOT_REDIRECT_URI: str
    SECRET_KEY: str

    class Config:
        env_file = ".env"

settings = Settings()
