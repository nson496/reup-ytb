import re
import logging
from typing import Optional, Dict, Any
import httpx
from bs4 import BeautifulSoup
from backend.core.config import settings

logger = logging.getLogger(__name__)

class YouTubeResolver:
    """
    Resolves YouTube channel inputs (/@handle, /channel/UC..., custom URLs)
    into standard channel ID (UC...), title, thumbnail, and uploads playlist ID (UU...).
    Supports both YouTube Data API and fallback HTML scraping.
    """

    @staticmethod
    def derive_uploads_playlist_id(channel_id: str) -> str:
        """
        YouTube convention: Channel ID starts with 'UC', 
        Uploads playlist ID starts with 'UU' followed by the exact same suffix.
        """
        if channel_id.startswith("UC"):
            return "UU" + channel_id[2:]
        return channel_id

    @classmethod
    async def resolve(cls, url_or_handle: str, api_key: Optional[str] = None) -> Dict[str, Any]:
        cleaned = url_or_handle.strip()
        api_key = api_key or settings.YOUTUBE_API_KEY
        
        # 1. Check if direct channel ID
        if re.match(r"^UC[\w-]{22}$", cleaned):
            channel_id = cleaned
            return await cls._resolve_by_channel_id(channel_id, api_key)
            
        # 2. Extract handle or channel ID from URL
        match_channel = re.search(r"youtube\.com/channel/(UC[\w-]{22})", cleaned)
        if match_channel:
            channel_id = match_channel.group(1)
            return await cls._resolve_by_channel_id(channel_id, api_key)

        match_handle = re.search(r"@([a-zA-Z0-9_\-\.]+)", cleaned)
        handle = match_handle.group(1) if match_handle else None
        
        # If handle found and API key available, try YouTube API forHandle
        if handle and api_key:
            try:
                res = await cls._resolve_handle_api(handle, api_key)
                if res:
                    return res
            except Exception as e:
                logger.warning("YouTube API handle lookup failed (%s); falling back to scraping.", type(e).__name__)

        # Fallback to scraping channel web page
        return await cls._resolve_by_scraping(cleaned)

    @classmethod
    async def _resolve_by_channel_id(cls, channel_id: str, api_key: Optional[str]) -> Dict[str, Any]:
        if api_key:
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    url = "https://www.googleapis.com/youtube/v3/channels"
                    params = {
                        "part": "snippet,contentDetails,statistics",
                        "id": channel_id,
                        "key": api_key
                    }
                    resp = await client.get(url, params=params)
                    if resp.status_code == 200:
                        data = resp.json()
                        items = data.get("items", [])
                        if items:
                            item = items[0]
                            snippet = item.get("snippet", {})
                            stats = item.get("statistics", {})
                            content_details = item.get("contentDetails", {})
                            uploads_id = content_details.get("relatedPlaylists", {}).get("uploads") or cls.derive_uploads_playlist_id(channel_id)
                            
                            return {
                                "channel_id": channel_id,
                                "handle": snippet.get("customUrl"),
                                "title": snippet.get("title", ""),
                                "description": snippet.get("description", ""),
                                "thumbnail_url": snippet.get("thumbnails", {}).get("high", {}).get("url") or snippet.get("thumbnails", {}).get("default", {}).get("url"),
                                "custom_url": snippet.get("customUrl"),
                                "uploads_playlist_id": uploads_id,
                                "subscriber_count": int(stats.get("subscriberCount", 0)) if stats.get("subscriberCount") else None,
                                "video_count": int(stats.get("videoCount", 0)) if stats.get("videoCount") else None,
                            }
            except Exception as e:
                logger.warning("YouTube API channel lookup failed (%s).", type(e).__name__)

        # Fallback scraping by channel URL
        return await cls._resolve_by_scraping(f"https://www.youtube.com/channel/{channel_id}")

    @classmethod
    async def _resolve_handle_api(cls, handle: str, api_key: str) -> Optional[Dict[str, Any]]:
        async with httpx.AsyncClient(timeout=10.0) as client:
            url = "https://www.googleapis.com/youtube/v3/channels"
            params = {
                "part": "snippet,contentDetails,statistics",
                "forHandle": handle if handle.startswith("@") else f"@{handle}",
                "key": api_key
            }
            resp = await client.get(url, params=params)
            if resp.status_code == 200:
                data = resp.json()
                items = data.get("items", [])
                if items:
                    item = items[0]
                    channel_id = item.get("id")
                    snippet = item.get("snippet", {})
                    stats = item.get("statistics", {})
                    content_details = item.get("contentDetails", {})
                    uploads_id = content_details.get("relatedPlaylists", {}).get("uploads") or cls.derive_uploads_playlist_id(channel_id)
                    return {
                        "channel_id": channel_id,
                        "handle": snippet.get("customUrl") or f"@{handle}",
                        "title": snippet.get("title", ""),
                        "description": snippet.get("description", ""),
                        "thumbnail_url": snippet.get("thumbnails", {}).get("high", {}).get("url") or snippet.get("thumbnails", {}).get("default", {}).get("url"),
                        "custom_url": snippet.get("customUrl"),
                        "uploads_playlist_id": uploads_id,
                        "subscriber_count": int(stats.get("subscriberCount", 0)) if stats.get("subscriberCount") else None,
                        "video_count": int(stats.get("videoCount", 0)) if stats.get("videoCount") else None,
                    }
        return None

    @classmethod
    async def _resolve_by_scraping(cls, input_str: str) -> Dict[str, Any]:
        """Scrape YouTube page HTML to find canonical channel ID and metadata."""
        if not input_str.startswith("http"):
            if input_str.startswith("@"):
                url = f"https://www.youtube.com/{input_str}"
            elif input_str.startswith("UC"):
                url = f"https://www.youtube.com/channel/{input_str}"
            else:
                url = f"https://www.youtube.com/@{input_str}"
        else:
            url = input_str

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
        }

        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                raise ValueError(f"Không thể truy cập YouTube URL (mã phản hồi: {resp.status_code}). Vui lòng kiểm tra lại đường dẫn.")
            
            html = resp.text

            # 1. Search for channel ID pattern
            # Pattern in meta canonical or itemProps
            channel_id_match = re.search(r'itemprop="channelId"\s+content="(UC[\w-]{22})"', html)
            if not channel_id_match:
                channel_id_match = re.search(r'"channelId":"(UC[\w-]{22})"', html)
            if not channel_id_match:
                channel_id_match = re.search(r'youtube\.com/channel/(UC[\w-]{22})', html)
            
            if not channel_id_match:
                raise ValueError("Không thể tìm thấy Channel ID từ đường dẫn này. Hãy thử nhập link /channel/UC... hoặc kiểm tra kênh có công khai không.")
            
            channel_id = channel_id_match.group(1)
            uploads_id = cls.derive_uploads_playlist_id(channel_id)

            soup = BeautifulSoup(html, "html.parser")
            
            # Title
            og_title = soup.find("meta", property="og:title")
            title = og_title["content"] if og_title and og_title.get("content") else ""
            if not title:
                title_tag = soup.find("title")
                title = title_tag.text.replace(" - YouTube", "").strip() if title_tag else channel_id

            # Description
            og_desc = soup.find("meta", property="og:description")
            desc = og_desc["content"] if og_desc and og_desc.get("content") else ""

            # Thumbnail
            og_image = soup.find("meta", property="og:image")
            thumb = og_image["content"] if og_image and og_image.get("content") else None

            # Handle
            handle_match = re.search(r'"vanityChannelUrl":"@([\w\.\-]+)"', html)
            handle = f"@{handle_match.group(1)}" if handle_match else None

            return {
                "channel_id": channel_id,
                "handle": handle,
                "title": title,
                "description": desc,
                "thumbnail_url": thumb,
                "custom_url": handle,
                "uploads_playlist_id": uploads_id,
                "subscriber_count": None,
                "video_count": None,
            }
