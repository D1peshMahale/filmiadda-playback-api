import os
import shutil
import subprocess
from pathlib import Path
import boto3
from botocore.config import Config
from dotenv import load_dotenv
from supabase import create_client

load_dotenv()

BUCKET = os.environ["TIGRIS_BUCKET_NAME"]
ENDPOINT = os.environ["TIGRIS_ENDPOINT_URL"]

s3 = boto3.client(
    "s3",
    endpoint_url=ENDPOINT,
    aws_access_key_id=os.environ["TIGRIS_ACCESS_KEY_ID"],
    aws_secret_access_key=os.environ["TIGRIS_SECRET_ACCESS_KEY"],
    region_name="auto",
    config=Config(s3={"addressing_style": "virtual"}),
)

supabase = create_client(
    os.environ["SUPABASE_URL"],
    os.environ["SUPABASE_SERVICE_ROLE_KEY"],
)


def get_duration_seconds(input_path: Path) -> int:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(input_path),
    ]
    out = subprocess.check_output(cmd).decode().strip()
    return int(float(out))


def transcode_to_hls(input_path: Path, slug: str) -> Path:
    out_dir = Path("hls_output") / slug
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "stream_0").mkdir(parents=True, exist_ok=True)
    (out_dir / "stream_1").mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg", "-y", "-i", str(input_path),
        "-filter_complex", "[0:v]split=2[v1][v2];[v1]scale=-2:720[v720];[v2]scale=-2:480[v480]",
        "-map", "[v720]", "-map", "0:a:0",
        "-c:v:0", "libx264", "-preset", "fast", "-crf", "24",
        "-c:a:0", "aac", "-b:a:0", "128k",
        "-map", "[v480]", "-map", "0:a:0",
        "-c:v:1", "libx264", "-preset", "fast", "-crf", "26",
        "-c:a:1", "aac", "-b:a:1", "96k",
        "-f", "hls", "-hls_time", "6", "-hls_playlist_type", "vod",
        "-master_pl_name", "master.m3u8",
        "-hls_segment_filename", str(out_dir / "stream_%v" / "seg_%03d.ts"),
        "-var_stream_map", "v:0,a:0 v:1,a:1",
        str(out_dir / "stream_%v" / "playlist.m3u8"),
    ]
    print(f"Transcoding {input_path.name} to 720p + 480p HLS...")
    subprocess.run(cmd, check=True)
    return out_dir


def upload_folder_to_tigris(local_dir: Path, slug: str) -> str:
    content_types = {
        ".m3u8": "application/vnd.apple.mpegurl",
        ".ts": "video/mp2t",
        ".vtt": "text/vtt",
        ".jpg": "image/jpeg",
        ".png": "image/png",
    }
    for file_path in local_dir.rglob("*"):
        if file_path.is_file():
            rel_key = f"videos/{slug}/{file_path.relative_to(local_dir).as_posix()}"
            ctype = content_types.get(file_path.suffix.lower(), "application/octet-stream")
            print(f"Uploading {rel_key}...")
            s3.upload_file(
                str(file_path),
                BUCKET,
                rel_key,
                ExtraArgs={"ContentType": ctype},
            )
    return f"videos/{slug}/master.m3u8"


def register_movie_in_supabase(
    slug: str,
    title: str,
    description: str,
    release_year: int,
    genres: list[str],
    poster_url: str,
    license_type: str,
    attribution_text: str,
    duration_sec: int,
    hls_key: str,
):
    title_res = (
        supabase.table("titles")
        .upsert(
            {
                "slug": slug,
                "title": title,
                "description": description,
                "type": "movie",
                "release_year": release_year,
                "duration_minutes": max(1, duration_sec // 60),
                "genres": genres,
                "poster_url": poster_url,
                "license_type": license_type,
                "attribution_text": attribution_text,
                "is_featured": True,
                "is_published": True,
            },
            on_conflict="slug",
        )
        .execute()
    )
    title_id = title_res.data[0]["id"]

    supabase.table("episodes").insert(
        {
            "title_id": title_id,
            "episode_number": 1,
            "episode_title": title,
            "synopsis": description,
            "duration_seconds": duration_sec,
            "hls_master_url": hls_key,
        }
    ).execute()
    print(f"Registered '{title}' in Supabase (ID: {title_id})")


if __name__ == "__main__":
    sample_mp4 = Path("raw_videos/spring.mp4")
    if not sample_mp4.exists():
        print("Place an .mp4 file in raw_videos/spring.mp4 first, then re-run.")
        raise SystemExit(1)

    slug = "spring-2019"
    dur = get_duration_seconds(sample_mp4)
    hls_dir = transcode_to_hls(sample_mp4, slug)
    hls_key = upload_folder_to_tigris(hls_dir, slug)
    register_movie_in_supabase(
        slug=slug,
        title="Spring",
        description="A shepherd girl and her dog face ancient spirits to continue the cycle of life.",
        release_year=2019,
        genres=["Animation", "Fantasy", "Adventure"],
        poster_url="https://upload.wikimedia.org/wikipedia/commons/thumb/4/4e/Spring_-_Blender_Open_Movie-poster.jpg/640px-Spring_-_Blender_Open_Movie-poster.jpg",
        license_type="cc_by",
        attribution_text="Spring (2019) — Blender Foundation | studio.blender.org (CC-BY 4.0)",
        duration_sec=dur,
        hls_key=hls_key,
    )
    print("Done! Video transcoded, uploaded to Tigris, and saved to Supabase.")
