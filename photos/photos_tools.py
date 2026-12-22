"""
Google Photos MCP Tools

This module provides MCP tools for interacting with Google Photos API using the universal service architecture.
Implements optimized patterns for Photos API including rate limiting, caching, and batch operations.
"""

import asyncio
from datetime import datetime

from fastmcp import FastMCP
from googleapiclient.errors import HttpError
from typing_extensions import Any, Callable, Dict, List, Optional

from auth.service_helpers import get_injected_service, request_service

# Configure module logger
from config.enhanced_logging import setup_logger
from tools.common_types import UserGoogleEmailPhotos

from .photos_types import (
    AlbumInfo,
    AlbumListResponse,
    CreateAlbumResponse,
    LibraryInfoResponse,
    PhotoDetailsResponse,
    PhotoInfo,
    PhotoListResponse,
    SearchPhotosResponse,
)

logger = setup_logger()

# The API maximums. Always ask for them: a small page can come back empty.
_ALBUM_PAGE_SIZE = 50
_MEDIA_PAGE_SIZE = 100
_MAX_PAGES = 50


async def _get_photos_service_with_fallback(user_google_email: str):
    """
    Get Photos service with fallback pattern.

    Args:
        user_google_email: User's Google email address

    Returns:
        Google Photos service instance
    """
    try:
        # Try to get service from middleware injection
        service_key = await request_service("photos")
        service = await get_injected_service(service_key)
        if service:
            logger.debug("Using middleware-injected Photos service")
            return service
    except Exception as e:
        logger.warning(f"Middleware service injection failed: {e}")

    # Fallback to direct service creation
    logger.info("Falling back to direct Photos service creation")
    from auth.compatibility_shim import CompatibilityShim
    from auth.service_manager import get_google_service

    # Get photos scopes. Only the app-created-data scopes survive Google's
    # March 31, 2025 Photos Library API changes - the broad photoslibrary
    # and photoslibrary.readonly scopes were retired and now return
    # 403 PERMISSION_DENIED. Listing/search only returns app-created content.
    try:
        shim = CompatibilityShim()
        scope_groups = shim.get_legacy_scope_groups()
        photos_scopes = [
            scope_groups.get(
                "photoslibrary_append",
                "https://www.googleapis.com/auth/photoslibrary.appendonly",
            ),
            # CRITICAL: App-created data scopes required for list/get operations
            scope_groups.get(
                "photoslibrary_readonly_appcreated",
                "https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata",
            ),
            scope_groups.get(
                "photoslibrary_edit_appcreated",
                "https://www.googleapis.com/auth/photoslibrary.edit.appcreateddata",
            ),
        ]
        logger.debug(f"Using Photos scopes from compatibility shim: {photos_scopes}")
    except Exception as e:
        logger.warning(f"Failed to get photos scopes from compatibility shim: {e}")
        # Fallback to hardcoded scopes - app-created data scopes only
        photos_scopes = [
            "https://www.googleapis.com/auth/photoslibrary.appendonly",
            "https://www.googleapis.com/auth/photoslibrary.readonly.appcreateddata",
            "https://www.googleapis.com/auth/photoslibrary.edit.appcreateddata",
        ]
        logger.debug(f"Using fallback Photos scopes: {photos_scopes}")

    return await get_google_service(
        user_email=user_google_email,
        service_type="photos",
        version="v1",
        scopes=photos_scopes,
    )


def _format_media_item(media_item: Dict) -> str:
    """Format a media item for display."""
    filename = media_item.get("filename", "Unknown")
    creation_time = media_item.get("mediaMetadata", {}).get("creationTime", "Unknown")
    width = media_item.get("mediaMetadata", {}).get("width", "Unknown")
    height = media_item.get("mediaMetadata", {}).get("height", "Unknown")
    mime_type = media_item.get("mimeType", "Unknown")

    return (
        f'📷 "{filename}" | {width}x{height} | {mime_type} | Created: {creation_time}'
    )


def _format_album(album: Dict) -> str:
    """Format an album for display."""
    title = album.get("title", "Untitled Album")
    media_count = album.get("mediaItemsCount", "Unknown")
    cover_photo_url = album.get("coverPhotoBaseUrl", "")

    return f'📁 "{title}" | Items: {media_count} | ID: {album.get("id", "Unknown")}'


async def _collect_pages(
    build_request: Callable[[Optional[str]], Any], key: str, limit: int
) -> List[Dict[str, Any]]:
    """Read pages until ``limit`` items or the end.

    A Photos page can be short, or even empty, while more pages follow, so one
    page is never the whole answer.
    """
    items: List[Dict[str, Any]] = []
    token: Optional[str] = None
    for _ in range(_MAX_PAGES):
        response = await asyncio.to_thread(build_request(token).execute)
        items.extend(response.get(key, []))
        token = response.get("nextPageToken")
        if not token or len(items) >= limit:
            break
    return items[:limit]


def setup_photos_tools(mcp: FastMCP) -> None:
    """
    Setup and register all Google Photos tools with the MCP server.

    Args:
        mcp: The FastMCP server instance to register tools with
    """
    logger.info("Setting up Google Photos tools")

    @mcp.tool(
        name="list_photos_albums",
        description="List the Google Photos albums this app created. Google does not let apps read other albums.",
        tags={"photos", "albums", "list", "google"},
        annotations={
            "title": "List Google Photos Albums",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def list_photos_albums(
        user_google_email: UserGoogleEmailPhotos = None,
        max_results: int = 25,
        exclude_non_app_created: bool = False,
    ) -> AlbumListResponse:
        """
        Lists photo albums from Google Photos that the user has access to.

        Args:
            user_google_email (str): The user's Google email address. Required.
            max_results (int): Maximum number of albums to return. Defaults to 25.
            exclude_non_app_created (bool): Exclude albums not created by the app. Defaults to False.

        Returns:
            AlbumListResponse: Structured list of photo albums with metadata.
        """
        logger.info("[list_photos_albums] Invoked")

        try:
            photos_service = await _get_photos_service_with_fallback(user_google_email)

            items = await _collect_pages(
                lambda token: photos_service.albums().list(
                    pageSize=_ALBUM_PAGE_SIZE,
                    pageToken=token,
                    excludeNonAppCreatedData=exclude_non_app_created,
                ),
                "albums",
                max_results,
            )

            # Convert to structured format
            albums: List[AlbumInfo] = []
            for album in items:
                album_info: AlbumInfo = {
                    "id": album.get("id", ""),
                    "title": album.get("title", "Untitled Album"),
                    "productUrl": album.get("productUrl"),
                    "mediaItemsCount": album.get("mediaItemsCount"),
                    "coverPhotoBaseUrl": album.get("coverPhotoBaseUrl"),
                    "coverPhotoMediaItemId": album.get("coverPhotoMediaItemId"),
                }
                albums.append(album_info)

            logger.info(
                f"Successfully listed {len(albums)} albums for {user_google_email}."
            )

            return AlbumListResponse(
                success=True,
                albums=albums,
                count=len(albums),
                excludeNonAppCreated=exclude_non_app_created,
                userEmail=user_google_email or "",
            )

        except HttpError as e:
            error_msg = f"Failed to list photo albums: {e}"
            logger.error(error_msg)
            return AlbumListResponse(
                success=False,
                albums=[],
                count=0,
                excludeNonAppCreated=exclude_non_app_created,
                userEmail=user_google_email or "",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error listing photo albums: {str(e)}"
            logger.error(error_msg)
            return AlbumListResponse(
                success=False,
                albums=[],
                count=0,
                excludeNonAppCreated=exclude_non_app_created,
                userEmail=user_google_email or "",
                error=error_msg,
            )

    @mcp.tool(
        name="search_photos",
        description=(
            "Search Google Photos by content category and/or date range, optionally scoped to one album via album_id.\n"
            "Use when: filtering photos inside a specific album, or simple library filters. To list an entire album unfiltered, use list_album_photos; for library-wide search with photo/video toggles and cached performance, use photos_smart_search.\n"
            "Behavior: read-only.\n"
            "Returns: matching photos with metadata and URLs (max_results caps output, default 25). Errors: invalid YYYY-MM-DD dates, unknown album_id, or missing Photos auth."
        ),
        tags={"photos", "search", "filter", "google"},
        annotations={
            "title": "Search Google Photos",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def search_photos(
        user_google_email: UserGoogleEmailPhotos = None,
        album_id: Optional[str] = None,
        content_categories: Optional[List[str]] = None,
        date_start: Optional[str] = None,
        date_end: Optional[str] = None,
        max_results: int = 25,
    ) -> SearchPhotosResponse:
        """
        Search for photos in Google Photos using various filters.

        Args:
            user_google_email (str): The user's Google email address. Required.
            album_id (str, optional): ID of album to search within.
            content_categories (List[str], optional): Content categories to filter by (e.g., PEOPLE, ANIMALS, FOOD).
            date_start (str, optional): Start date in YYYY-MM-DD format.
            date_end (str, optional): End date in YYYY-MM-DD format.
            max_results (int): Maximum number of photos to return. Defaults to 25.

        Returns:
            SearchPhotosResponse: Structured search results with photos and metadata.
        """
        logger.info("[search_photos] Invoked")

        filters_applied = {
            "album_id": album_id,
            "content_categories": content_categories,
            "date_start": date_start,
            "date_end": date_end,
            "max_results": max_results,
        }

        try:
            photos_service = await _get_photos_service_with_fallback(user_google_email)

            # Build filters
            filters = {}

            if content_categories:
                filters["contentFilter"] = {
                    "includedContentCategories": [
                        cat.upper() for cat in content_categories
                    ]
                }

            if date_start or date_end:
                date_filter = {"ranges": [{}]}
                if date_start:
                    start_date = datetime.strptime(date_start, "%Y-%m-%d").date()
                    date_filter["ranges"][0]["startDate"] = {
                        "year": start_date.year,
                        "month": start_date.month,
                        "day": start_date.day,
                    }
                if date_end:
                    end_date = datetime.strptime(date_end, "%Y-%m-%d").date()
                    date_filter["ranges"][0]["endDate"] = {
                        "year": end_date.year,
                        "month": end_date.month,
                        "day": end_date.day,
                    }
                filters["dateFilter"] = date_filter

            # Build search request
            search_body: Dict[str, Any] = {"pageSize": _MEDIA_PAGE_SIZE}

            if album_id:
                search_body["albumId"] = album_id

            if filters:
                search_body["filters"] = filters

            media_items = await _collect_pages(
                lambda token: photos_service.mediaItems().search(
                    body={**search_body, "pageToken": token} if token else search_body
                ),
                "mediaItems",
                max_results,
            )

            # Convert to PhotoInfo objects
            photos: List[PhotoInfo] = []
            for item in media_items:
                metadata = item.get("mediaMetadata", {})
                photo_metadata = metadata.get("photo", {})

                photo_info = PhotoInfo(
                    id=item.get("id", ""),
                    filename=item.get("filename", "Unknown"),
                    mimeType=item.get("mimeType", "Unknown"),
                    baseUrl=item.get("baseUrl", ""),
                    productUrl=item.get("productUrl"),
                    description=item.get("description"),
                    creationTime=metadata.get("creationTime", "Unknown"),
                    width=metadata.get("width"),
                    height=metadata.get("height"),
                    cameraMake=photo_metadata.get("cameraMake"),
                    cameraModel=photo_metadata.get("cameraModel"),
                    focalLength=photo_metadata.get("focalLength"),
                    apertureFNumber=photo_metadata.get("apertureFNumber"),
                    isoEquivalent=photo_metadata.get("isoEquivalent"),
                    exposureTime=photo_metadata.get("exposureTime"),
                )
                photos.append(photo_info)

            if not photos:
                text_summary = (
                    f"No photos found matching the criteria for {user_google_email}."
                )
            else:
                media_list = [_format_media_item(item) for item in media_items]
                text_summary = (
                    f"Successfully found {len(photos)} photos for {user_google_email}:\n"
                    + "\n".join(media_list)
                )

            logger.info(
                f"Successfully found {len(photos)} photos for {user_google_email}."
            )

            return SearchPhotosResponse(
                success=True,
                photos=photos,
                count=len(photos),
                filters_applied=filters_applied,
                user_email=user_google_email or "",
                text_summary=text_summary,
            )

        except HttpError as e:
            error_msg = f"Failed to search photos: {e}"
            logger.error(error_msg)
            return SearchPhotosResponse(
                success=False,
                user_email=user_google_email or "",
                filters_applied=filters_applied,
                text_summary=f"Failed to search photos: {e}",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error searching photos: {str(e)}"
            logger.error(error_msg)
            return SearchPhotosResponse(
                success=False,
                user_email=user_google_email or "",
                filters_applied=filters_applied,
                text_summary=f"Unexpected error searching photos: {str(e)}",
                error=error_msg,
            )

    @mcp.tool(
        name="list_album_photos",
        description=(
            "List every photo in one Google Photos album, unfiltered.\n"
            "Use when: you have an album_id and want its full contents. To filter within an album, use search_photos with album_id; to search across albums, use photos_smart_search.\n"
            "Behavior: read-only.\n"
            "Returns: photos with metadata and URLs, capped at max_results (default 50). Errors: unknown album_id or missing Photos auth."
        ),
        tags={"photos", "album", "list", "google"},
        annotations={
            "title": "List Album Photos",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def list_album_photos(
        user_google_email: str, album_id: str, max_results: int = 50
    ) -> PhotoListResponse:
        """
        Get all photos from a specific album.

        Args:
            user_google_email (str): The user's Google email address. Required.
            album_id (str): The ID of the album. Required.
            max_results (int): Maximum number of photos to return. Defaults to 50.

        Returns:
            PhotoListResponse: Structured list of photos with metadata.
        """
        logger.info(
            f"[list_album_photos] Invoked. Email: '{user_google_email}', Album: {album_id}"
        )

        try:
            photos_service = await _get_photos_service_with_fallback(user_google_email)

            search_body = {"albumId": album_id, "pageSize": _MEDIA_PAGE_SIZE}
            items = await _collect_pages(
                lambda token: photos_service.mediaItems().search(
                    body={**search_body, "pageToken": token} if token else search_body
                ),
                "mediaItems",
                max_results,
            )

            # Convert to structured format
            photos: List[PhotoInfo] = []
            for item in items:
                metadata = item.get("mediaMetadata", {})
                photo_metadata = metadata.get("photo", {})

                photo_info: PhotoInfo = {
                    "id": item.get("id", ""),
                    "filename": item.get("filename", "Unknown"),
                    "mimeType": item.get("mimeType", "Unknown"),
                    "baseUrl": item.get("baseUrl", ""),
                    "productUrl": item.get("productUrl"),
                    "description": item.get("description"),
                    "creationTime": metadata.get("creationTime", "Unknown"),
                    "width": metadata.get("width"),
                    "height": metadata.get("height"),
                    "cameraMake": photo_metadata.get("cameraMake"),
                    "cameraModel": photo_metadata.get("cameraModel"),
                    "focalLength": photo_metadata.get("focalLength"),
                    "apertureFNumber": photo_metadata.get("apertureFNumber"),
                    "isoEquivalent": photo_metadata.get("isoEquivalent"),
                    "exposureTime": photo_metadata.get("exposureTime"),
                }
                photos.append(photo_info)

            logger.info(
                f"Successfully retrieved {len(photos)} photos for {user_google_email}."
            )

            return PhotoListResponse(
                success=True,
                photos=photos,
                count=len(photos),
                albumId=album_id,
                userEmail=user_google_email or "",
            )

        except HttpError as e:
            error_msg = f"Failed to get album photos: {e}"
            logger.error(error_msg)
            return PhotoListResponse(
                success=False,
                photos=[],
                count=0,
                albumId=album_id,
                userEmail=user_google_email or "",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error getting album photos: {str(e)}"
            logger.error(error_msg)
            return PhotoListResponse(
                success=False,
                photos=[],
                count=0,
                albumId=album_id,
                userEmail=user_google_email or "",
                error=error_msg,
            )

    @mcp.tool(
        name="get_photo_details",
        description="Get detailed information about a specific photo",
        tags={"photos", "details", "metadata", "google"},
        annotations={
            "title": "Get Photo Details",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def get_photo_details(
        user_google_email: str, media_item_id: str
    ) -> PhotoDetailsResponse:
        """
        Get detailed information about a specific photo.

        Args:
            user_google_email (str): The user's Google email address. Required.
            media_item_id (str): The ID of the media item. Required.

        Returns:
            PhotoDetailsResponse: Structured photo details with metadata.
        """
        logger.info(
            f"[get_photo_details] Invoked. Email: '{user_google_email}', Media ID: {media_item_id}"
        )

        try:
            photos_service = await _get_photos_service_with_fallback(user_google_email)

            get_request = photos_service.mediaItems().get(mediaItemId=media_item_id)
            media_item = await asyncio.to_thread(get_request.execute)

            # Extract detailed metadata
            filename = media_item.get("filename", "Unknown")
            mime_type = media_item.get("mimeType", "Unknown")
            base_url = media_item.get("baseUrl", "")

            metadata = media_item.get("mediaMetadata", {})
            creation_time = metadata.get("creationTime", "Unknown")
            width = metadata.get("width", "Unknown")
            height = metadata.get("height", "Unknown")

            # Photo-specific metadata
            photo_metadata = metadata.get("photo", {})
            camera_make = photo_metadata.get("cameraMake")
            camera_model = photo_metadata.get("cameraModel")
            focal_length = photo_metadata.get("focalLength")
            aperture = photo_metadata.get("apertureFNumber")
            iso = photo_metadata.get("isoEquivalent")
            exposure_time = photo_metadata.get("exposureTime")

            # Build PhotoInfo object
            photo_info = PhotoInfo(
                id=media_item.get("id", media_item_id),
                filename=filename,
                mimeType=mime_type,
                baseUrl=base_url,
                productUrl=media_item.get("productUrl"),
                description=media_item.get("description"),
                creationTime=creation_time,
                width=width if width != "Unknown" else None,
                height=height if height != "Unknown" else None,
                cameraMake=camera_make,
                cameraModel=camera_model,
                focalLength=focal_length,
                apertureFNumber=aperture,
                isoEquivalent=iso,
                exposureTime=exposure_time,
            )

            text_summary = (
                f"Photo Details for {media_item_id}\n\n"
                f"Basic Information:\n"
                f"- Filename: {filename}\n"
                f"- Type: {mime_type}\n"
                f"- Dimensions: {width}x{height}\n"
                f"- Created: {creation_time}\n"
                f"- Base URL: {base_url[:50]}{'...' if len(base_url) > 50 else ''}\n\n"
                f"Camera Information:\n"
                f"- Make: {camera_make or 'Unknown'}\n"
                f"- Model: {camera_model or 'Unknown'}\n"
                f"- Focal Length: {focal_length or 'Unknown'}\n"
                f"- Aperture: f/{aperture or 'Unknown'}\n"
                f"- ISO: {iso or 'Unknown'}\n"
                f"- Exposure: {exposure_time or 'Unknown'}s"
            )

            logger.info(
                f"Successfully retrieved photo details for {user_google_email}."
            )

            return PhotoDetailsResponse(
                success=True,
                photo=photo_info,
                media_item_id=media_item_id,
                user_email=user_google_email,
                text_summary=text_summary,
            )

        except HttpError as e:
            error_msg = f"Failed to get photo details: {e}"
            logger.error(error_msg)
            return PhotoDetailsResponse(
                success=False,
                media_item_id=media_item_id,
                user_email=user_google_email,
                text_summary=f"Failed to get photo details: {e}",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error getting photo details: {str(e)}"
            logger.error(error_msg)
            return PhotoDetailsResponse(
                success=False,
                media_item_id=media_item_id,
                user_email=user_google_email,
                text_summary=f"Unexpected error getting photo details: {str(e)}",
                error=error_msg,
            )

    @mcp.tool(
        name="create_photos_album",
        description=(
            "Create a new album in Google Photos, or rename an existing "
            "app-created album by passing its album_id"
        ),
        tags={"photos", "album", "create", "rename", "google"},
        annotations={
            "title": "Create or Rename Photos Album",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    async def create_photos_album(
        user_google_email: str, title: str, album_id: Optional[str] = None
    ) -> CreateAlbumResponse:
        """
        Create a new album in Google Photos, or rename an existing one.

        Renaming uses albums.patch, which requires the
        photoslibrary.edit.appcreateddata scope and only works on albums
        created by this app.

        Args:
            user_google_email (str): The user's Google email address. Required.
            title (str): The album title. Required.
            album_id (Optional[str]): If provided, rename this app-created
                album to `title` instead of creating a new album.

        Returns:
            CreateAlbumResponse: Structured response with album details.
        """
        action = "rename" if album_id else "create"
        logger.info(
            f"[create_photos_album] Invoked. Email: '{user_google_email}', "
            f"Title: {title}, Action: {action}"
        )

        try:
            photos_service = await _get_photos_service_with_fallback(user_google_email)

            if album_id:
                patch_request = photos_service.albums().patch(
                    id=album_id, updateMask="title", body={"title": title}
                )
                album = await asyncio.to_thread(patch_request.execute)
                message = (
                    f"Successfully renamed album {album_id} to '{title}' "
                    f"for {user_google_email}."
                )
            else:
                album_body = {"album": {"title": title}}
                create_request = photos_service.albums().create(body=album_body)
                album = await asyncio.to_thread(create_request.execute)
                album_id = album.get("id")
                message = f"Successfully created album '{title}' for {user_google_email}. ID: {album_id}"

            album_url = album.get("productUrl")

            logger.info(
                f"Successfully {action}d album for {user_google_email}. ID: {album_id}"
            )

            return CreateAlbumResponse(
                success=True,
                album_id=album_id,
                album_title=title,
                product_url=album_url,
                user_email=user_google_email,
                message=message,
            )

        except HttpError as e:
            error_msg = f"Failed to {action} album: {e}"
            logger.error(error_msg)
            return CreateAlbumResponse(
                success=False,
                album_id=album_id,
                album_title=title,
                user_email=user_google_email,
                message=error_msg,
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error during album {action}: {str(e)}"
            logger.error(error_msg)
            return CreateAlbumResponse(
                success=False,
                album_id=album_id,
                album_title=title,
                user_email=user_google_email,
                message=error_msg,
                error=error_msg,
            )

    @mcp.tool(
        name="get_photos_library_info",
        description="Get information about the user's Google Photos library",
        tags={"photos", "library", "info", "google"},
        annotations={
            "title": "Get Photos Library Info",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def get_photos_library_info(user_google_email: str) -> LibraryInfoResponse:
        """
        Get summary information about the user's Google Photos library.

        Args:
            user_google_email (str): The user's Google email address. Required.

        Returns:
            LibraryInfoResponse: Structured summary of the Photos library including album and photo counts.
        """
        logger.info("[get_photos_library_info] Invoked")

        try:
            photos_service = await _get_photos_service_with_fallback(user_google_email)

            # Get albums count
            albums_raw = await _collect_pages(
                lambda token: photos_service.albums().list(
                    pageSize=_ALBUM_PAGE_SIZE, pageToken=token
                ),
                "albums",
                _MAX_PAGES * _ALBUM_PAGE_SIZE,
            )
            album_count = len(albums_raw)

            # Get recent photos to estimate library size
            search_body = {"pageSize": 100}
            search_request = photos_service.mediaItems().search(body=search_body)
            search_response = await asyncio.to_thread(search_request.execute)
            recent_photos = search_response.get("mediaItems", [])

            # Convert albums to AlbumInfo objects
            recent_albums: List[AlbumInfo] = []
            for album in albums_raw[:5]:
                album_info = AlbumInfo(
                    id=album.get("id", ""),
                    title=album.get("title", "Untitled Album"),
                    productUrl=album.get("productUrl"),
                    mediaItemsCount=album.get("mediaItemsCount"),
                    coverPhotoBaseUrl=album.get("coverPhotoBaseUrl"),
                    coverPhotoMediaItemId=album.get("coverPhotoMediaItemId"),
                )
                recent_albums.append(album_info)

            text_summary = (
                f"Google Photos Library Summary for {user_google_email}\n\n"
                f"Library Statistics:\n"
                f"- Albums: {album_count}\n"
                f"- Recent photos accessed: {len(recent_photos)}\n"
                f"- Total library size: Use search filters for accurate counts\n\n"
                f"Recent Albums:\n"
            )

            # Show recent albums
            for album in albums_raw[:5]:
                text_summary += f"- {_format_album(album)}\n"

            if album_count > 5:
                text_summary += f"... and {album_count - 5} more albums\n"

            logger.info("Successfully retrieved library info.")

            return LibraryInfoResponse(
                success=True,
                album_count=album_count,
                recent_photos_count=len(recent_photos),
                recent_albums=recent_albums,
                user_email=user_google_email,
                text_summary=text_summary,
            )

        except HttpError as e:
            error_msg = f"Failed to get library info: {e}"
            logger.error(error_msg)
            return LibraryInfoResponse(
                success=False,
                user_email=user_google_email,
                text_summary=f"Failed to get library info: {e}",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error getting library info: {str(e)}"
            logger.error(error_msg)
            return LibraryInfoResponse(
                success=False,
                user_email=user_google_email,
                text_summary=f"Unexpected error getting library info: {str(e)}",
                error=error_msg,
            )

    logger.info("✅ Google Photos tools setup complete")
