"""Shared async MongoDB client with short timeouts so DB hiccups never stall voice chat."""
from motor.motor_asyncio import AsyncIOMotorClient
from config import Config

mongo_client = AsyncIOMotorClient(
    Config.MONGO_URL or "mongodb://127.0.0.1:27017",
    serverSelectionTimeoutMS=5000,
    connectTimeoutMS=5000,
    socketTimeoutMS=10000,
)
database = mongo_client[Config.DB_NAME]


async def ping_database() -> bool:
    await mongo_client.admin.command("ping")
    return True
