#!/usr/bin/env python3
"""
YouTube Summarizer - Universal YouTube Video Summarization Tool

Usage:
  youtube-summarizer --url "https://youtube.com/watch?v=VIDEO_ID"
  youtube-summarizer --channel "UC_x5XG1OV2P6uZZ5FSM9Ttw" --hours 24
  youtube-summarizer --config channels.json --daily --output /tmp/youtube_summary.json
"""

import argparse
import html as html_mod
import json
import os
import re
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import requests

DEFAULT_MIN_DURATION = 300
DEFAULT_HOURS_LOOKBACK = 24
DEFAULT_MAX_VIDEOS_PER_CHANNEL = 5
DEFAULT_OUTPUT = "/tmp/youtube_summary.json"
DEFAULT_BASE_URL = os.environ.get("OPENCLAW_BASE_URL", "http://localhost:3000/v1")
DEFAULT_MODEL = os.environ.get("YOUTUBE_SUMMARIZER_MODEL", "gpt-4o-mini")
CF_PROXY_URL = os.environ.get("CF_PROXY_URL", "").strip()
REQUEST_TIMEOUT = 15

SUMMARY_PROMPT_TEMPLATE = """You are a professional content analyst. Please generate an in-depth, practical summary (at least 300 words) for the following YouTube video transcript.

Video Title: {title}
Channel: {channel}
Duration: {duration}
Transcript: {transcript}

Please output strictly in the following format (no preamble):

### 🎯 Core Problem/Innovation
- Summarize in one sentence what problem the video addresses
- What novel perspectives or technical breakthroughs are presented

### 💡 Key Arguments (detailed, 2-3 sentences each)
1. **Argument 1**: Detailed explanation with specific data, examples, or evidence
2. **Argument 2**: ...
3. **Argument 3**: ...

### 🛠️ Practical Steps (if applicable)
1. Step 1: Specific instructions
2. Step 2: ...

### 💰 Value & Application
- Who would benefit from this content
- How to apply it to real work/life situations

### ⚠️ Considerations
- Risks, limitations, and important notes"""


def build_api_base_url() -> str:
    return DEFAULT_BASE_URL.rstrip("/")


def get_openclaw_token() -> Optional[str]:
    return os.environ.get("OPENCLAW_GATEWAY_TOKEN") or os.environ.get("OPENAI_API_KEY")


def extract_video_id(value: str) -> Optional[str]:
    value = value.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
        return value

    patterns = [
        r"[?&]v=([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"/shorts/([A-Za-z0-9_-]{11})",
        r"/embed/([A-Za-z0-9_-]{11})",
    ]
    for pattern in patterns:
        match = re.search(pattern, value)
        if match:
            return match.group(1)
    return None


def get_channel_videos(channel_id: str, hours: int, max_videos: int, min_duration: int) -> List[Dict]:
    """Get recent videos from a YouTube channel using yt-dlp."""
    del hours  # Best-effort only, yt-dlp flat playlist does not reliably expose recentness.
    videos = []

    if channel_id.startswith("UC") and len(channel_id) == 24:
        url = f"https://www.youtube.com/channel/{channel_id}/videos"
    elif channel_id.startswith("http"):
        url = channel_id.rstrip("/") + "/videos"
    else:
        url = f"https://www.youtube.com/@{channel_id}/videos"

    try:
        result = subprocess.run(
            [
                "yt-dlp",
                "--flat-playlist",
                "--no-warnings",
                "-J",
                "--playlist-end",
                str(max_videos * 2),
                url,
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )

        if result.returncode != 0:
            print(f"⚠️ yt-dlp error for {channel_id}: {result.stderr[:200]}", file=sys.stderr)
            return []

        data = json.loads(result.stdout)
        entries = data.get("entries", [])

        for entry in entries:
            if not entry:
                continue

            video_id = entry.get("id")
            if not video_id:
                continue

            if entry.get("duration") and entry.get("duration") < min_duration:
                continue

            videos.append(
                {
                    "id": video_id,
                    "title": entry.get("title", "Unknown"),
                    "channel": entry.get("channel", entry.get("uploader", "Unknown")),
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                    "duration_hint": entry.get("duration"),
                }
            )

            if len(videos) >= max_videos:
                break

    except Exception as exc:
        print(f"⚠️ Error fetching channel {channel_id}: {exc}", file=sys.stderr)

    return videos


def get_video_details(video_id: str) -> Optional[Dict]:
    try:
        result = subprocess.run(
            [
                "yt-dlp",
                "--no-warnings",
                "-j",
                "--no-download",
                f"https://www.youtube.com/watch?v={video_id}",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

        if result.returncode != 0:
            return None

        data = json.loads(result.stdout)
        duration = data.get("duration", 0)

        return {
            "title": data.get("title", "Unknown"),
            "channel": data.get("channel", data.get("uploader", "Unknown")),
            "duration_seconds": duration,
            "duration": f"{duration // 60}:{duration % 60:02d}",
            "description": data.get("description", "")[:1000],
            "published": data.get("upload_date", ""),
            "view_count": data.get("view_count", 0),
            "like_count": data.get("like_count", 0),
        }
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
        return None


def get_transcript(video_id: str) -> Optional[str]:
    transcript = _get_transcript_innertube_proxy(video_id)
    if transcript:
        return transcript

    transcript = _get_transcript_ytapi(video_id)
    if transcript:
        return transcript

    return None


def _parse_caption_xml(xml_text: str) -> List[str]:
    try:
        root = ET.fromstring(xml_text)
        texts = []

        for p_tag in root.findall(".//p"):
            words = []
            for s_tag in p_tag.findall("s"):
                if s_tag.text:
                    words.append(html_mod.unescape(s_tag.text.strip()))
            if words:
                texts.append(" ".join(words))
            elif p_tag.text:
                texts.append(html_mod.unescape(p_tag.text.strip()))

        if not texts:
            for elem in root.findall(".//text"):
                if elem.text:
                    texts.append(html_mod.unescape(elem.text.strip()))

        return [text for text in texts if text]
    except Exception:
        return []


def _download_caption(url: str) -> Optional[str]:
    if CF_PROXY_URL:
        try:
            proxied = CF_PROXY_URL + urllib.parse.quote(url, safe="")
            response = requests.get(proxied, timeout=REQUEST_TIMEOUT)
            if response.status_code == 200 and response.text.strip():
                return response.text
        except requests.RequestException:
            pass

    try:
        response = requests.get(url, timeout=REQUEST_TIMEOUT)
        if response.status_code == 200 and response.text.strip():
            return response.text
    except requests.RequestException:
        pass

    return None


def _extract_innertube_api_key(html_text: str) -> Optional[str]:
    match = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', html_text)
    return match.group(1) if match else None


def _fetch_video_page(video_id: str) -> Optional[str]:
    try:
        response = requests.get(
            f"https://www.youtube.com/watch?v={video_id}",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.6261.94 Safari/537.36"
            },
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code == 200 and response.text:
            return response.text
    except Exception:
        pass
    return None


def _fetch_caption_tracks_with_clients(video_id: str, api_key: str) -> List[Dict]:
    url = f"https://www.youtube.com/youtubei/v1/player?key={api_key}"
    client_attempts = [
        {
            "user_agent": "com.google.android.youtube/21.02.35 (Linux; U; Android 11) gzip",
            "client": {
                "hl": "en",
                "gl": "US",
                "clientName": "ANDROID",
                "clientVersion": "21.02.35",
                "androidSdkVersion": 30,
                "osName": "Android",
                "osVersion": "11",
                "platform": "MOBILE",
            },
        },
        {
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.6261.94 Safari/537.36",
            "client": {
                "hl": "en",
                "gl": "US",
                "clientName": "WEB",
                "clientVersion": "2.20240619.06.00",
            },
        },
        {
            "user_agent": "Mozilla/5.0 (Chromecast; Android TV 10) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.5993.99 Safari/537.36",
            "client": {
                "hl": "en",
                "gl": "US",
                "clientName": "TVHTML5_SIMPLY_EMBEDDED_PLAYER",
                "clientVersion": "2.0",
                "clientScreen": "EMBED",
                "platform": "TV",
                "deviceMake": "Google",
                "deviceModel": "Chromecast",
                "osName": "Android",
                "osVersion": "10",
            },
        },
        {
            "user_agent": "com.google.ios.youtube/19.09.3 (iPhone; CPU iPhone OS 17_5 like Mac OS X)",
            "client": {
                "hl": "en",
                "gl": "US",
                "clientName": "IOS",
                "clientVersion": "19.09.3",
                "deviceMake": "Apple",
                "deviceModel": "iPhone16,2",
                "osName": "iOS",
                "osVersion": "17.5",
            },
        },
    ]

    for attempt in client_attempts:
        try:
            response = requests.post(
                url,
                headers={
                    "User-Agent": attempt["user_agent"],
                    "Content-Type": "application/json",
                },
                json={
                    "videoId": video_id,
                    "context": {"client": attempt["client"]},
                    "contentCheckOk": True,
                    "racyCheckOk": True,
                },
                timeout=REQUEST_TIMEOUT,
            )
            if response.status_code != 200:
                continue
            data = response.json()
            captions = data.get("captions")
            if not captions:
                continue
            tracks = captions.get("playerCaptionsTracklistRenderer", {}).get("captionTracks") or []
            if tracks:
                return tracks
        except Exception:
            continue
    return []


def _pick_caption_track(tracks: List[Dict]) -> Optional[Dict]:
    if not tracks:
        return None
    for preferred in ["en", "zh-Hans", "zh-Hant", "zh"]:
        for track in tracks:
            if track.get("languageCode") == preferred:
                return track
    return tracks[0]


def _get_transcript_innertube_proxy(video_id: str) -> Optional[str]:
    try:
        video_page_html = _fetch_video_page(video_id)
        if not video_page_html:
            return None

        api_key = _extract_innertube_api_key(video_page_html)
        if not api_key:
            return None

        caption_tracks = _fetch_caption_tracks_with_clients(video_id, api_key)
        selected_track = _pick_caption_track(caption_tracks)
        if not selected_track:
            return None

        cap_url = selected_track.get("baseUrl")
        if not cap_url:
            return None

        xml_text = _download_caption(cap_url)
        if not xml_text:
            return None

        texts = _parse_caption_xml(xml_text)
        if not texts:
            return None

        result = " ".join(texts).strip()
        return result if len(result) > 50 else None
    except Exception:
        return None


def _get_transcript_ytapi(video_id: str) -> Optional[str]:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi

        api = YouTubeTranscriptApi()
        fetched = api.fetch(video_id, languages=["zh-Hans", "zh-Hant", "en"])
        transcript = " ".join([item["text"] for item in fetched])
        return transcript if len(transcript) > 50 else None
    except Exception:
        return None


def generate_summary(title: str, channel: str, duration: str, transcript: str, model: str) -> Optional[str]:
    token = get_openclaw_token()
    if not token:
        print("⚠️ No OPENCLAW_GATEWAY_TOKEN or OPENAI_API_KEY found in environment", file=sys.stderr)
        return None

    prompt = SUMMARY_PROMPT_TEMPLATE.format(
        title=title,
        channel=channel,
        duration=duration,
        transcript=transcript[:8000],
    )

    try:
        response = requests.post(
            f"{build_api_base_url()}/chat/completions",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 2000,
            },
            timeout=120,
        )

        if response.status_code == 200:
            result = response.json()
            return result["choices"][0]["message"]["content"]

        print(f"⚠️ LLM API error: {response.status_code} {response.text[:300]}", file=sys.stderr)
        return None
    except Exception as exc:
        print(f"⚠️ Summary generation error: {exc}", file=sys.stderr)
        return None


def process_video(video_id: str, title: Optional[str], channel: Optional[str], model: str) -> Dict:
    print(f"📹 Processing: {video_id}")

    details = get_video_details(video_id)
    if not details:
        return {
            "video_id": video_id,
            "title": title or "Unknown",
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "error": "Failed to fetch video details",
        }

    transcript = get_transcript(video_id)
    has_transcript = transcript is not None

    result = {
        "video_id": video_id,
        "title": title or details.get("title", "Unknown"),
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "channel": channel or details.get("channel", "Unknown"),
        "duration": details["duration"],
        "published": details["published"],
        "has_transcript": has_transcript,
        "metadata": {
            "view_count": details.get("view_count", 0),
            "like_count": details.get("like_count", 0),
        },
    }

    if has_transcript:
        print(f"  ✅ Transcript: {len(transcript)} chars")
        summary = generate_summary(result["title"], result["channel"], details["duration"], transcript, model)
        if summary:
            result["summary"] = summary
            print(f"  ✅ Summary: {len(summary)} chars")
        else:
            result["summary"] = "⚠️ Summary generation failed\n\nTranscript was available, but the LLM call did not succeed."
    else:
        result["summary"] = (
            f"📺 **Transcript unavailable**\n\n"
            f"A detailed summary could not be generated because captions were not available.\n\n"
            f"Best effort based on title: {result['title']}"
        )
        print("  ⚠️ No transcript available")

    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="YouTube Summarizer")
    parser.add_argument("--url", help="Single video URL or video ID")
    parser.add_argument("--channel", help="Channel ID or handle")
    parser.add_argument("--config", help="Config file path (JSON)")
    parser.add_argument("--daily", action="store_true", help="Daily batch mode (requires --config)")
    parser.add_argument("--hours", type=int, default=DEFAULT_HOURS_LOOKBACK, help="Hours to look back")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="Output JSON file")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="LLM model used for summaries")
    parser.add_argument("--min-duration-seconds", type=int, default=DEFAULT_MIN_DURATION, help="Skip videos shorter than this")

    args = parser.parse_args()

    results = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "items": [],
        "stats": {"total_videos": 0, "with_transcript": 0, "without_transcript": 0},
    }

    if args.url:
        video_id = extract_video_id(args.url)
        if not video_id:
            print("❌ Could not extract a valid YouTube video ID from --url", file=sys.stderr)
            sys.exit(1)
        result = process_video(video_id, None, None, args.model)
        results["items"].append(result)
        results["stats"]["total_videos"] = 1
        if result.get("has_transcript"):
            results["stats"]["with_transcript"] = 1
        else:
            results["stats"]["without_transcript"] = 1
    elif args.channel:
        videos = get_channel_videos(args.channel, args.hours, DEFAULT_MAX_VIDEOS_PER_CHANNEL, args.min_duration_seconds)
        print(f"📺 Found {len(videos)} videos from channel")

        for video in videos:
            result = process_video(video["id"], video["title"], video["channel"], args.model)
            results["items"].append(result)
            results["stats"]["total_videos"] += 1
            if result.get("has_transcript"):
                results["stats"]["with_transcript"] += 1
            else:
                results["stats"]["without_transcript"] += 1
    elif args.daily and args.config:
        with open(args.config, "r", encoding="utf-8") as file_handle:
            config = json.load(file_handle)

        channels = config.get("channels", [])
        hours = config.get("hours_lookback", args.hours)
        max_videos = config.get("max_videos_per_channel", DEFAULT_MAX_VIDEOS_PER_CHANNEL)
        min_duration = config.get("min_duration_seconds", args.min_duration_seconds)

        print(f"📺 Processing {len(channels)} channels")

        for channel in channels:
            channel_id = channel.get("id") or channel.get("url")
            channel_name = channel.get("name", "Unknown")

            print(f"\n🔍 Channel: {channel_name}")
            videos = get_channel_videos(channel_id, hours, max_videos, min_duration)
            print(f"  Found {len(videos)} videos")

            for video in videos:
                result = process_video(video["id"], video["title"], channel_name, args.model)
                results["items"].append(result)
                results["stats"]["total_videos"] += 1
                if result.get("has_transcript"):
                    results["stats"]["with_transcript"] += 1
                else:
                    results["stats"]["without_transcript"] += 1
    else:
        parser.print_help()
        sys.exit(1)

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with open(output_path, "w", encoding="utf-8") as file_handle:
        json.dump(results, file_handle, indent=2, ensure_ascii=False)

    print(f"\n✅ Output written to: {output_path}")
    print(f"📊 Stats: {results['stats']}")


if __name__ == "__main__":
    main()
