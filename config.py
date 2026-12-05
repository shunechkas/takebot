import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_ID"])
CHANNEL_ID = int(os.environ["CHANNEL_ID"])
CHANNEL_LINK = os.environ["CHANNEL_LINK"]
MOD_GROUP_ID = int(os.environ["MOD_GROUP_ID"])
MOD_TOPIC_ID = int(os.getenv("MOD_TOPIC_ID") or "0") or None

AI_API_KEY = os.getenv("AI_API_KEY", "")
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai")
AI_MODEL = os.getenv("AI_MODEL", "gemini-flash-lite-latest")

DB_PATH = os.getenv("DB_PATH", "bot.db")
