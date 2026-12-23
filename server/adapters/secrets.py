"""Tokens live only in AWS Secrets Manager: secret "marketing-autopilot/<brand>" holding a JSON object, for example
{"telegram_bot_token", "telegram_chat_id", "meta_token", "ig_user_id", "fb_page_id", "yt_client_id", "yt_client_secret", "yt_refresh_token"}."""
import json, os

_cache = {}

def brand_secret(brand, client=None):
    if brand in _cache:
        return _cache[brand]
    if client is None:
        import boto3
        client = boto3.client("secretsmanager", region_name=os.environ.get("AWS_REGION", "ap-south-1"))
    v = json.loads(client.get_secret_value(SecretId=f"marketing-autopilot/{brand}")["SecretString"])
    _cache[brand] = v
    return v
