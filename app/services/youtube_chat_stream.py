"""Encaminha o chat público do YouTube como ações JSON do yt-dlp."""

import sys

from yt_dlp import YoutubeDL
from yt_dlp.downloader.youtube_live_chat import YoutubeLiveChatFD


def main(video_id: str) -> int:
    options = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 10,
        "retries": 0,
        "fragment_retries": 0,
    }
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
        subtitles = (info.get("subtitles") or {}).get("live_chat", [])
        chat = next((item for item in subtitles if item.get("protocol") == "youtube_live_chat"), None)
        if chat is None:
            print("Chat público indisponível para esta transmissão.", file=sys.stderr)
            return 2
        success, _ = YoutubeLiveChatFD(ydl, options).download("-", chat, subtitle=True)
        return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
