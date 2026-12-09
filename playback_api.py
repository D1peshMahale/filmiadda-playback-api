import os
from urllib.parse import quote, urljoin
import boto3
from botocore.config import Config
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse
from supabase import create_client

load_dotenv()

app = FastAPI(title="FilmiAdda Playback API")

@app.get("/health")
def health():
    return {"status": "ok"}

s3 = boto3.client(
    "s3",
    endpoint_url=os.environ["TIGRIS_ENDPOINT_URL"],
    aws_access_key_id=os.environ["TIGRIS_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["TIGRIS_SECRET_ACCESS_KEY"],
    region_name="auto",
    config=Config(s3={"addressing_style": "virtual"}),
)
bucket = os.environ["TIGRIS_BUCKET_NAME"]
supabase = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_SERVICE_ROLE_KEY"],
)


def verify_user(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    user_res = supabase.auth.get_user(token)
    if not user_res or not user_res.user:
        raise HTTPException(status_code=401, detail="Invalid session token")
    return user_res.user


def sign_key(key: str, expires_in: int = 3600) -> str:
    clean_key = key.replace("\\", "/").lstrip("/")
    return s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": clean_key},
        ExpiresIn=expires_in,
    )


def rewrite_master_playlist(playlist_text: str, base_key: str, slug: str) -> str:
    clean_base = base_key.replace("\\", "/")
    base_dir = clean_base.rsplit("/", 1)[0] + "/"
    lines = []
    for line in playlist_text.splitlines():
        stripped = line.strip().replace("\\", "/")
        if not stripped or stripped.startswith("#"):
            lines.append(line)
        else:
            resolved_key = urljoin(base_dir, stripped)
            lines.append(f"/playback/{slug}/variant.m3u8?variant_key={quote(resolved_key, safe='')}")
    return "\n".join(lines) + "\n"


def rewrite_variant_playlist(playlist_text: str, base_key: str, expires_in: int = 3600) -> str:
    clean_base = base_key.replace("\\", "/")
    base_dir = clean_base.rsplit("/", 1)[0] + "/"
    lines = []
    for line in playlist_text.splitlines():
        stripped = line.strip().replace("\\", "/")
        if not stripped or stripped.startswith("#"):
            lines.append(line)
        else:
            resolved_key = urljoin(base_dir, stripped)
            lines.append(sign_key(resolved_key, expires_in=expires_in))
    return "\n".join(lines) + "\n"


@app.get("/playback/{slug}/master.m3u8", response_class=PlainTextResponse)
def get_master_playlist(slug: str, authorization: str | None = Header(default=None)):
    verify_user(authorization)
    res = supabase.table("titles").select("id, slug").eq("slug", slug).single().execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Title not found")

    ep_res = (
        supabase.table("episodes")
        .select("hls_master_url")
        .eq("title_id", res.data["id"])
        .order("episode_number")
        .limit(1)
        .execute()
    )
    if not ep_res.data or not ep_res.data[0].get("hls_master_url"):
        raise HTTPException(status_code=404, detail="Stream not found")

    master_key = ep_res.data[0]["hls_master_url"]
    obj = s3.get_object(Bucket=bucket, Key=master_key)
    raw_m3u8 = obj["Body"].read().decode("utf-8")
    rewritten = rewrite_master_playlist(raw_m3u8, master_key, slug)
    return PlainTextResponse(content=rewritten, media_type="application/vnd.apple.mpegurl")


@app.get("/playback/{slug}/variant.m3u8", response_class=PlainTextResponse)
def get_variant_playlist(slug: str, variant_key: str, authorization: str | None = Header(default=None)):
    verify_user(authorization)
    clean_variant = variant_key.replace("\\", "/")
    if not clean_variant.startswith(f"videos/{slug}/"):
        raise HTTPException(status_code=403, detail="Invalid variant path")
    obj = s3.get_object(Bucket=bucket, Key=clean_variant)
    raw_m3u8 = obj["Body"].read().decode("utf-8")
    rewritten = rewrite_variant_playlist(raw_m3u8, clean_variant)
    return PlainTextResponse(content=rewritten, media_type="application/vnd.apple.mpegurl")

