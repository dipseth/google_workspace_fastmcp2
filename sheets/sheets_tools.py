"""
Google Sheets MCP Tools

This module provides MCP tools for interacting with Google Sheets API using the universal service architecture.
"""

import asyncio
import json
import re

from fastmcp import FastMCP
from googleapiclient.errors import HttpError
from pydantic import Field
from typing_extensions import Annotated, Any, List, Optional, Union

from auth.service_helpers import get_injected_service, get_service, request_service

# Configure module logger
from config.enhanced_logging import setup_logger

# Import our custom type for consistent parameter definition
from tools.common_types import UserGoogleEmailSheets

from .sheets_types import (
    BatchModifyValuesResponse,
    BatchUpdateSheetResponse,
    CreateSheetResponse,
    CreateSpreadsheetResponse,
    FormatRangeResponse,
    SheetInfo,
    SheetModifyResponse,
    SheetValuesResponse,
    SpreadsheetDetailsResponse,
    SpreadsheetInfo,
    SpreadsheetListResponse,
)

logger = setup_logger()


def _parse_json_list(value: Any, field_name: str) -> Optional[List[Any]]:
    """
    Helper function to parse JSON strings or return lists as-is.
    Used for handling MCP client inputs that send JSON strings instead of Python lists.

    Args:
        value: The value to parse (could be string, list, or None)
        field_name: Name of the field for error messages

    Returns:
        List if successful, None if value is None

    Raises:
        ValueError: If parsing fails or type is invalid
    """
    if value is None:
        return None

    # If it's already a list, validate and return it
    if isinstance(value, list):
        return value

    # If it's a string, try to parse as JSON
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
            else:
                raise ValueError(
                    f"Invalid JSON structure for {field_name}: expected list, got {type(parsed).__name__}"
                )
        except json.JSONDecodeError as e:
            raise ValueError(
                f"Invalid JSON in {field_name}: {e}. Expected valid JSON string or Python list."
            )

    raise ValueError(
        f"Invalid type for {field_name}: expected string (JSON) or list, got {type(value).__name__}"
    )


def _parse_color(value: Any, field_name: str) -> Optional[dict]:
    """A Sheets color from ``#RRGGBB``, ``#RGB``, a dict, or a JSON string."""
    if isinstance(value, str):
        match = re.fullmatch(r"#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", value.strip())
        if match:
            digits = match.group(1)
            if len(digits) == 3:
                digits = "".join(d * 2 for d in digits)
            return {
                name: int(digits[i : i + 2], 16) / 255
                for name, i in (("red", 0), ("green", 2), ("blue", 4))
            }
    return _parse_json_dict(value, field_name)


def _parse_json_dict(value: Any, field_name: str) -> Optional[dict]:
    """
    Helper function to parse JSON strings or return dicts as-is.
    Used for handling MCP client inputs that send JSON strings instead of Python dicts.

    Args:
        value: The value to parse (could be string, dict, or None)
        field_name: Name of the field for error messages

    Returns:
        Dict if successful, None if value is None

    Raises:
        ValueError: If parsing fails or type is invalid
    """
    if value is None:
        return None

    # If it's already a dict, return it
    if isinstance(value, dict):
        return value

    # If it's a string, try to parse as JSON
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
            else:
                raise ValueError(
                    f"Invalid JSON structure for {field_name}: expected dict, got {type(parsed).__name__}"
                )
        except json.JSONDecodeError as e:
            raise ValueError(
                f"Invalid JSON in {field_name}: {e}. Expected valid JSON string or Python dict."
            )

    raise ValueError(
        f"Invalid type for {field_name}: expected string (JSON) or dict, got {type(value).__name__}"
    )


_SCALAR_CELL_TYPES = (str, int, float, bool, type(None))


def _parse_str_list(value: Any, field_name: str) -> Optional[List[str]]:
    """
    Like _parse_json_list, but a bare (non-JSON) string is treated as a single item.

    MCP clients send list parameters three ways: a real list, a JSON-encoded list,
    or — for a single value — just the bare string. All three are accepted here.

    Accepts: None | list[str] | '["A", "B"]' | '"A"' | 'A'  ->  None | list[str]

    Raises:
        ValueError: If the value is not a string/list, or any item is not a string.
    """
    if value is None:
        return None

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = [value]
        else:
            if isinstance(parsed, str):
                parsed = [parsed]
            elif not isinstance(parsed, list):
                # A bare name that happens to be valid JSON ("2024", "true")
                # is still a name, not a number or a boolean.
                parsed = [value]
        value = parsed

    if not isinstance(value, list):
        raise ValueError(
            f"Invalid type for {field_name}: expected string or list of strings, got {type(value).__name__}"
        )
    if not all(isinstance(item, str) for item in value):
        raise ValueError(f"All {field_name} must be strings.")
    return value


def _validate_2d_values(parsed_values: List[Any]) -> Optional[str]:
    """
    Validate a parsed values payload is a 2D array of scalar cells.

    Returns an error message string if invalid, or None if valid.
    """
    if not all(
        isinstance(row, list)
        and all(isinstance(cell, _SCALAR_CELL_TYPES) for cell in row)
        for row in parsed_values
    ):
        return "Values must be a 2D array of scalar cells (strings, numbers, booleans, or null)."
    return None


async def _get_sheets_service_with_fallback(user_google_email: str):
    """
    Get Sheets service with fallback pattern.

    Args:
        user_google_email: User's Google email address

    Returns:
        Google Sheets service instance
    """
    try:
        # Try to get service from middleware injection
        service_key = await request_service("sheets")
        service = await get_injected_service(service_key)
        if service:
            logger.debug("Using middleware-injected Sheets service")
            return service
    except Exception as e:
        logger.warning(f"Middleware service injection failed: {e}")

    # Fallback to direct service creation
    logger.info("Falling back to direct Sheets service creation")
    from auth.compatibility_shim import CompatibilityShim
    from auth.service_manager import get_google_service

    # Get sheets scopes using compatibility shim
    try:
        shim = CompatibilityShim()
        sheets_scopes = [
            shim.get_legacy_scope_groups()["sheets_write"],
        ]
    except Exception as e:
        logger.warning(f"Failed to get sheets scopes from compatibility shim: {e}")
        # Fallback to hardcoded scopes
        sheets_scopes = [
            "https://www.googleapis.com/auth/spreadsheets",
        ]

    return await get_google_service(
        user_email=user_google_email,
        service_type="sheets",
        version="v4",
        scopes=sheets_scopes,
    )


def setup_sheets_tools(mcp: FastMCP) -> None:
    """
    Setup and register all Google Sheets tools with the MCP server.

    Args:
        mcp: The FastMCP server instance to register tools with
    """
    logger.info("Setting up Google Sheets tools")

    @mcp.tool(
        name="list_spreadsheets",
        description="List spreadsheets from Google Drive that the user has access to",
        tags={"sheets", "drive", "list", "google"},
        annotations={
            "title": "List Google Spreadsheets",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def list_spreadsheets(
        user_google_email: UserGoogleEmailSheets = None, max_results: int = 25
    ) -> SpreadsheetListResponse:
        """
        Lists spreadsheets from Google Drive that the user has access to.

        Args:
            user_google_email (str): The user's Google email address. Required.
            max_results (int): Maximum number of spreadsheets to return. Must be between 1 and 1000. Defaults to 25.

        Returns:
            SpreadsheetListResponse: Structured list of spreadsheets with metadata.
        """
        logger.info(
            f"[list_spreadsheets] Invoked. Email: '{user_google_email}', max_results: {max_results}"
        )

        # Validate max_results parameter
        if max_results < 1:
            max_results = 1
            logger.warning("max_results was less than 1, setting to 1")
        elif max_results > 1000:
            max_results = 1000
            logger.warning("max_results was greater than 1000, setting to 1000")

        try:
            # Get Drive service (spreadsheets are stored in Drive)
            drive_service_key = await request_service("drive")

            try:
                # Try to get the injected service from middleware
                drive_service = await get_injected_service(drive_service_key)
                logger.info(
                    f"Successfully retrieved injected Drive service for {user_google_email}"
                )

            except RuntimeError as e:
                if (
                    "not yet fulfilled" in str(e).lower()
                    or "service injection" in str(e).lower()
                ):
                    # Middleware injection failed, fall back to direct service creation
                    logger.warning(
                        f"Middleware injection unavailable, falling back to direct service creation for {user_google_email}"
                    )

                    try:
                        # Use the same helper function pattern as Gmail
                        drive_service = await get_service("drive", user_google_email)
                        logger.info(
                            f"Successfully created Drive service directly for {user_google_email}"
                        )

                    except Exception as direct_error:
                        logger.error(
                            f"Direct Drive service creation failed for {user_google_email}: {direct_error}"
                        )
                        return SpreadsheetListResponse(
                            items=[],
                            count=0,
                            userEmail=user_google_email or "",
                            error="Failed to create Google Drive service. Please check your credentials and permissions.",
                        )
                else:
                    # Different type of RuntimeError, log and fail
                    logger.error(
                        f"Drive service injection error for {user_google_email}: {e}"
                    )
                    return SpreadsheetListResponse(
                        items=[],
                        count=0,
                        userEmail=user_google_email or "",
                        error=f"Drive service injection error: {e}",
                    )

            except Exception as e:
                logger.error(
                    f"Unexpected error getting Drive service for {user_google_email}: {e}"
                )
                return SpreadsheetListResponse(
                    items=[],
                    count=0,
                    userEmail=user_google_email or "",
                    error=f"Unexpected error getting Drive service: {e}",
                )

            files_response = await asyncio.to_thread(
                drive_service.files()
                .list(
                    q="mimeType='application/vnd.google-apps.spreadsheet'",
                    pageSize=max_results,
                    fields="files(id,name,modifiedTime,webViewLink)",
                    orderBy="modifiedTime desc",
                )
                .execute
            )

            files = files_response.get("files", [])

            # Convert to structured format
            spreadsheets: List[SpreadsheetInfo] = []
            for file in files:
                spreadsheet_info: SpreadsheetInfo = {
                    "id": file.get("id", ""),
                    "name": file.get("name", "Unknown"),
                    "modifiedTime": file.get("modifiedTime"),
                    "webViewLink": file.get("webViewLink"),
                    "mimeType": "application/vnd.google-apps.spreadsheet",
                }
                spreadsheets.append(spreadsheet_info)

            logger.info(
                f"Successfully listed {len(spreadsheets)} spreadsheets for {user_google_email}."
            )

            return SpreadsheetListResponse(
                items=spreadsheets,  # Changed from 'spreadsheets' to 'items' to match TypedDict
                count=len(spreadsheets),
                userEmail=user_google_email or "",
            )

        except HttpError as e:
            error_msg = f"Failed to list spreadsheets: {e}"
            logger.error(f"❌ {error_msg}")
            return SpreadsheetListResponse(
                items=[], count=0, userEmail=user_google_email or "", error=error_msg
            )
        except Exception as e:
            error_msg = f"Unexpected error listing spreadsheets: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return SpreadsheetListResponse(
                items=[], count=0, userEmail=user_google_email or "", error=error_msg
            )

    @mcp.tool(
        name="get_spreadsheet_info",
        description="Get information about a specific spreadsheet including its sheets",
        tags={"sheets", "info", "metadata", "google"},
        annotations={
            "title": "Get Spreadsheet Information",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def get_spreadsheet_info(
        spreadsheet_id: str,
        user_google_email: UserGoogleEmailSheets = None,
        fields: Annotated[
            Optional[str],
            Field(
                default=None,
                description=(
                    "Optional Google API field mask to read back detail beyond sheet titles/dimensions — "
                    "formatting, conditional format rules, charts, merges, data validation, etc. "
                    'Examples: "sheets(properties,conditionalFormats)", "sheets(properties,charts)", '
                    '"sheets(properties(title,sheetId),data(rowData(values(userEnteredFormat))))". '
                    "When provided, the raw API response is returned in the 'raw' field. "
                    "Warning: grid-data masks can return large payloads; scope them tightly."
                ),
            ),
        ] = None,
    ) -> SpreadsheetDetailsResponse:
        """
        Gets information about a specific spreadsheet including its sheets.

        Args:
            user_google_email (str): The user's Google email address. Required.
            spreadsheet_id (str): The ID of the spreadsheet to get info for. Required.
            fields (Optional[str]): Google API field mask for detailed read-back (formatting, charts, conditional formats, ...). The raw response is returned in 'raw'.

        Returns:
            SpreadsheetDetailsResponse: Structured spreadsheet information including title and sheets list.
        """
        logger.info(
            f"[get_spreadsheet_info] Invoked. Email: '{user_google_email}', Spreadsheet ID: {spreadsheet_id}, fields: {fields}"
        )

        try:
            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            request_kwargs: dict = {"spreadsheetId": spreadsheet_id}
            if fields:
                request_kwargs["fields"] = fields

            spreadsheet = await asyncio.to_thread(
                sheets_service.spreadsheets().get(**request_kwargs).execute
            )

            title = spreadsheet.get("properties", {}).get("title", "Unknown")
            sheets = spreadsheet.get("sheets", [])
            spreadsheet_url = spreadsheet.get("spreadsheetUrl")

            sheets_info: List[SheetInfo] = []
            for sheet in sheets:
                sheet_props = sheet.get("properties", {})
                sheet_info: SheetInfo = {
                    "sheetId": sheet_props.get("sheetId", 0),
                    "title": sheet_props.get("title", "Unknown"),
                    "index": sheet_props.get("index", 0),
                    "rowCount": sheet_props.get("gridProperties", {}).get(
                        "rowCount", 0
                    ),
                    "columnCount": sheet_props.get("gridProperties", {}).get(
                        "columnCount", 0
                    ),
                }
                sheets_info.append(sheet_info)

            logger.info(
                f"Successfully retrieved info for spreadsheet {spreadsheet_id} for {user_google_email}."
            )

            return SpreadsheetDetailsResponse(
                spreadsheetId=spreadsheet_id,
                title=title,
                sheets=sheets_info,
                sheetCount=len(sheets),
                spreadsheetUrl=spreadsheet_url,
                raw=spreadsheet if fields else None,
            )

        except HttpError as e:
            error_msg = f"Failed to get spreadsheet info: {e}"
            logger.error(f"❌ {error_msg}")
            return SpreadsheetDetailsResponse(
                spreadsheetId=spreadsheet_id,
                title="",
                sheets=[],
                sheetCount=0,
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error getting spreadsheet info: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return SpreadsheetDetailsResponse(
                spreadsheetId=spreadsheet_id,
                title="",
                sheets=[],
                sheetCount=0,
                error=error_msg,
            )

    @mcp.tool(
        name="read_sheet_values",
        description="Read values from a specific range in a Google Sheet",
        tags={"sheets", "read", "values", "data", "google"},
        annotations={
            "title": "Read Sheet Values",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def read_sheet_values(
        spreadsheet_id: str,
        user_google_email: UserGoogleEmailSheets = None,
        range_name: str = "A1:Z1000",
        value_render_option: Annotated[
            Optional[str],
            Field(
                default=None,
                description=(
                    "How values should be rendered. One of: "
                    "FORMATTED_VALUE (default), UNFORMATTED_VALUE, FORMULA. "
                    "If omitted, the Google Sheets API default is used."
                ),
            ),
        ] = None,
        date_time_render_option: Annotated[
            Optional[str],
            Field(
                default=None,
                description=(
                    "How dates, times, and durations should be rendered. One of: "
                    "SERIAL_NUMBER, FORMATTED_STRING. "
                    "If omitted, the Google Sheets API default is used."
                ),
            ),
        ] = None,
    ) -> SheetValuesResponse:
        """
        Reads values from a specific range in a Google Sheet.

        Args:
            user_google_email (str): The user's Google email address. Required.
            spreadsheet_id (str): The ID of the spreadsheet. Required.
            range_name (str): The range to read (e.g., "Sheet1!A1:D10", "A1:D10"). Defaults to "A1:Z1000".

        Returns:
            SheetValuesResponse: Structured response with the values from the specified range.
        """
        logger.info(
            f"[read_sheet_values] Invoked. Email: '{user_google_email}', Spreadsheet: {spreadsheet_id}, "
            f"Range: {range_name}, value_render_option: {value_render_option}, date_time_render_option: {date_time_render_option}"
        )

        try:
            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            # Optional rendering parameters (mirrors Google Sheets API Values.get)
            request_kwargs: dict = {
                "spreadsheetId": spreadsheet_id,
                "range": range_name,
            }
            if value_render_option:
                request_kwargs["valueRenderOption"] = value_render_option
            if date_time_render_option:
                request_kwargs["dateTimeRenderOption"] = date_time_render_option

            result = await asyncio.to_thread(
                sheets_service.spreadsheets().values().get(**request_kwargs).execute
            )

            values = result.get("values", [])

            # Calculate row and column counts
            row_count = len(values)
            column_count = max(len(row) for row in values) if values else 0

            logger.info(
                f"Successfully read {row_count} rows from range '{range_name}' for {user_google_email}."
            )

            return SheetValuesResponse(
                spreadsheetId=spreadsheet_id,
                range=range_name,
                values=values,
                rowCount=row_count,
                columnCount=column_count,
            )

        except HttpError as e:
            error_msg = f"Failed to read sheet values: {e}"
            logger.error(f"❌ {error_msg}")
            return SheetValuesResponse(
                spreadsheetId=spreadsheet_id,
                range=range_name,
                values=[],
                rowCount=0,
                columnCount=0,
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error reading sheet values: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return SheetValuesResponse(
                spreadsheetId=spreadsheet_id,
                range=range_name,
                values=[],
                rowCount=0,
                columnCount=0,
                error=error_msg,
            )

    @mcp.tool(
        name="modify_sheet_values",
        description="Modify values in a specific range of a Google Sheet - can write, update, append, or clear values",
        tags={"sheets", "write", "update", "append", "clear", "google"},
        annotations={
            "title": "Modify Sheet Values",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    async def modify_sheet_values(
        spreadsheet_id: str,
        range_name: str,
        values: Annotated[
            Optional[Union[str, List[List[Any]]]],
            Field(
                default=None,
                description='2D array of values to write/update. Cells may be strings, numbers, booleans, or null (numbers/booleans are written as real values with RAW input). Can be Python list [["a", 1], ["b", 2.5]] or JSON string. Required unless clear_values=True.',
            ),
        ] = None,
        value_input_option: Annotated[
            str,
            Field(
                default="USER_ENTERED",
                description="How to interpret input values: 'RAW' (values not parsed) or 'USER_ENTERED' (values parsed as if typed by user)",
            ),
        ] = "USER_ENTERED",
        clear_values: Annotated[
            bool,
            Field(
                default=False,
                description="If True, clears the range instead of writing values. When True, 'values' parameter is ignored.",
            ),
        ] = False,
        append: Annotated[
            bool,
            Field(
                default=False,
                description="If True, appends values as new rows after the last row of data in the table containing range_name, instead of overwriting the range.",
            ),
        ] = False,
        user_google_email: UserGoogleEmailSheets = None,
    ) -> SheetModifyResponse:
        """
        Modifies values in a specific range of a Google Sheet - can write, update, append, or clear values.

        Args:
            spreadsheet_id (str): The ID of the spreadsheet. Required.
            range_name (str): The range to modify (e.g., "Sheet1!A1:D10", "A1:D10"). Required.
            values (Optional[Union[str, List[List[Any]]]]): 2D array of scalar values to write/update. Can be Python list or JSON string. Required unless clear_values=True.
            value_input_option (str): How to interpret input values ("RAW" or "USER_ENTERED"). Defaults to "USER_ENTERED".
            clear_values (bool): If True, clears the range instead of writing values. Defaults to False.
            append (bool): If True, appends values after the last row of the table containing the range. Defaults to False.
            user_google_email (str): The user's Google email address. Auto-injected by middleware if not provided.

        Returns:
            SheetModifyResponse: Structured response with details of the modification operation.
        """
        operation = "clear" if clear_values else ("append" if append else "update")
        logger.info(
            f"[modify_sheet_values] Invoked. Operation: {operation}, Email: '{user_google_email}', Spreadsheet: {spreadsheet_id}, Range: {range_name}"
        )

        try:
            if clear_values and append:
                return SheetModifyResponse(
                    spreadsheetId=spreadsheet_id,
                    range=range_name,
                    operation="error",
                    success=False,
                    message="",
                    error="'clear_values' and 'append' are mutually exclusive.",
                )

            # Parse values parameter to handle JSON strings from MCP clients
            parsed_values = None
            if values is not None:
                try:
                    parsed_values = _parse_json_list(values, "values")
                    if parsed_values:
                        validation_error = _validate_2d_values(parsed_values)
                        if validation_error:
                            return SheetModifyResponse(
                                spreadsheetId=spreadsheet_id,
                                range=range_name,
                                operation="error",
                                success=False,
                                message="",
                                error=validation_error,
                            )
                except ValueError as e:
                    return SheetModifyResponse(
                        spreadsheetId=spreadsheet_id,
                        range=range_name,
                        operation="error",
                        success=False,
                        message="",
                        error=str(e),
                    )

            if not clear_values and not parsed_values:
                return SheetModifyResponse(
                    spreadsheetId=spreadsheet_id,
                    range=range_name,
                    operation="error",
                    success=False,
                    message="",
                    error="Either 'values' must be provided or 'clear_values' must be True.",
                )

            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            if clear_values:
                result = await asyncio.to_thread(
                    sheets_service.spreadsheets()
                    .values()
                    .clear(spreadsheetId=spreadsheet_id, range=range_name)
                    .execute
                )

                cleared_range = result.get("clearedRange", range_name)
                logger.info(
                    f"Successfully cleared range '{cleared_range}' for {user_google_email}."
                )

                return SheetModifyResponse(
                    spreadsheetId=spreadsheet_id,
                    range=range_name,
                    operation="clear",
                    clearedRange=cleared_range,
                    success=True,
                    message=f"Successfully cleared range '{cleared_range}' in spreadsheet {spreadsheet_id}.",
                )
            elif append:
                body = {"values": parsed_values}

                result = await asyncio.to_thread(
                    sheets_service.spreadsheets()
                    .values()
                    .append(
                        spreadsheetId=spreadsheet_id,
                        range=range_name,
                        valueInputOption=value_input_option,
                        insertDataOption="INSERT_ROWS",
                        body=body,
                    )
                    .execute
                )

                updates = result.get("updates", {})
                updated_range = updates.get("updatedRange")
                updated_cells = updates.get("updatedCells", 0)
                updated_rows = updates.get("updatedRows", 0)
                updated_columns = updates.get("updatedColumns", 0)

                logger.info(
                    f"Successfully appended {updated_rows} rows at '{updated_range}' for {user_google_email}."
                )

                return SheetModifyResponse(
                    spreadsheetId=spreadsheet_id,
                    range=range_name,
                    operation="append",
                    updatedRange=updated_range,
                    updatedCells=updated_cells,
                    updatedRows=updated_rows,
                    updatedColumns=updated_columns,
                    success=True,
                    message=f"Successfully appended {updated_rows} rows at '{updated_range}' in spreadsheet {spreadsheet_id}.",
                )
            else:
                body = {"values": parsed_values}

                result = await asyncio.to_thread(
                    sheets_service.spreadsheets()
                    .values()
                    .update(
                        spreadsheetId=spreadsheet_id,
                        range=range_name,
                        valueInputOption=value_input_option,
                        body=body,
                    )
                    .execute
                )

                updated_cells = result.get("updatedCells", 0)
                updated_rows = result.get("updatedRows", 0)
                updated_columns = result.get("updatedColumns", 0)

                logger.info(
                    f"Successfully updated {updated_cells} cells for {user_google_email}."
                )

                return SheetModifyResponse(
                    spreadsheetId=spreadsheet_id,
                    range=range_name,
                    operation="update",
                    updatedRange=result.get("updatedRange"),
                    updatedCells=updated_cells,
                    updatedRows=updated_rows,
                    updatedColumns=updated_columns,
                    success=True,
                    message=f"Successfully updated range '{range_name}' in spreadsheet {spreadsheet_id}. Updated: {updated_cells} cells, {updated_rows} rows, {updated_columns} columns.",
                )

        except HttpError as e:
            error_msg = f"Failed to modify sheet values: {e}"
            logger.error(f"❌ {error_msg}")
            return SheetModifyResponse(
                spreadsheetId=spreadsheet_id,
                range=range_name,
                operation=operation,
                success=False,
                message="",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error modifying sheet values: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return SheetModifyResponse(
                spreadsheetId=spreadsheet_id,
                range=range_name,
                operation=operation,
                success=False,
                message="",
                error=error_msg,
            )

    @mcp.tool(
        name="create_spreadsheet",
        description="Create a new Google Spreadsheet",
        tags={"sheets", "create", "new", "google"},
        annotations={
            "title": "Create New Spreadsheet",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    async def create_spreadsheet(
        title: str,
        user_google_email: UserGoogleEmailSheets = None,
        sheet_names: Annotated[
            Optional[Union[str, List[str]]],
            Field(
                default=None,
                description='Sheet names to create. Accepts a list ["Sheet1", "Sheet2"], a JSON string \'["Sheet1", "Sheet2"]\', or a single name "Sheet1". If not provided, creates one sheet with default name.',
            ),
        ] = None,
    ) -> CreateSpreadsheetResponse:
        """
        Creates a new Google Spreadsheet.

        Args:
            title (str): The title of the new spreadsheet. Required.
            user_google_email (str): The user's Google email address. Auto-injected by middleware if not provided.
            sheet_names (Optional[Union[str, List[str]]]): Sheet names to create. A list, a JSON-encoded list, or a single name as a plain string. If not provided, creates one sheet with default name.

        Returns:
            CreateSpreadsheetResponse: Structured response with information about the newly created spreadsheet.
        """
        logger.info(
            f"[create_spreadsheet] Invoked. Email: '{user_google_email}', Title: {title}"
        )

        parsed_sheet_names: Optional[List[str]] = None

        try:
            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            # Accept a list, a JSON-encoded list, or a single bare sheet name.
            # Never echo the raw input into `sheets` — the response model
            # requires a list, and a stray string there used to crash the tool.
            try:
                parsed_sheet_names = _parse_str_list(sheet_names, "sheet_names")
            except ValueError as e:
                return CreateSpreadsheetResponse(
                    spreadsheetId="",
                    spreadsheetUrl="",
                    title=title,
                    sheets=None,
                    success=False,
                    message="",
                    error=str(e),
                )

            spreadsheet_body = {"properties": {"title": title}}

            if parsed_sheet_names:
                spreadsheet_body["sheets"] = [
                    {"properties": {"title": sheet_name}}
                    for sheet_name in parsed_sheet_names
                ]

            spreadsheet = await asyncio.to_thread(
                sheets_service.spreadsheets().create(body=spreadsheet_body).execute
            )

            spreadsheet_id = spreadsheet.get("spreadsheetId")
            spreadsheet_url = spreadsheet.get("spreadsheetUrl")

            logger.info(
                f"Successfully created spreadsheet for {user_google_email}. ID: {spreadsheet_id}"
            )

            return CreateSpreadsheetResponse(
                spreadsheetId=spreadsheet_id,
                spreadsheetUrl=spreadsheet_url,
                title=title,
                sheets=parsed_sheet_names,
                success=True,
                message=f"Successfully created spreadsheet '{title}' for {user_google_email}. ID: {spreadsheet_id}",
            )

        except HttpError as e:
            error_msg = f"Failed to create spreadsheet: {e}"
            logger.error(f"❌ {error_msg}")
            return CreateSpreadsheetResponse(
                spreadsheetId="",
                spreadsheetUrl="",
                title=title,
                sheets=parsed_sheet_names
                or (sheet_names if isinstance(sheet_names, list) else None),
                success=False,
                message="",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error creating spreadsheet: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return CreateSpreadsheetResponse(
                spreadsheetId="",
                spreadsheetUrl="",
                title=title,
                sheets=parsed_sheet_names
                or (sheet_names if isinstance(sheet_names, list) else None),
                success=False,
                message="",
                error=error_msg,
            )

    @mcp.tool(
        name="create_sheet",
        description="Create a new sheet within an existing spreadsheet",
        tags={"sheets", "create", "add", "google"},
        annotations={
            "title": "Create New Sheet",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    async def create_sheet(
        spreadsheet_id: str,
        sheet_name: str,
        user_google_email: UserGoogleEmailSheets = None,
    ) -> CreateSheetResponse:
        """
        Creates a new sheet within an existing spreadsheet.

        Args:
            user_google_email (str): The user's Google email address. Required.
            spreadsheet_id (str): The ID of the spreadsheet. Required.
            sheet_name (str): The name of the new sheet. Required.

        Returns:
            CreateSheetResponse: Structured response with confirmation of the sheet creation.
        """
        logger.info(
            f"[create_sheet] Invoked. Email: '{user_google_email}', Spreadsheet: {spreadsheet_id}, Sheet: {sheet_name}"
        )

        try:
            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            request_body = {
                "requests": [{"addSheet": {"properties": {"title": sheet_name}}}]
            }

            response = await asyncio.to_thread(
                sheets_service.spreadsheets()
                .batchUpdate(spreadsheetId=spreadsheet_id, body=request_body)
                .execute
            )

            sheet_id = response["replies"][0]["addSheet"]["properties"]["sheetId"]

            logger.info(
                f"Successfully created sheet for {user_google_email}. Sheet ID: {sheet_id}"
            )

            return CreateSheetResponse(
                spreadsheetId=spreadsheet_id,
                sheetId=sheet_id,
                sheetName=sheet_name,
                success=True,
                message=f"Successfully created sheet '{sheet_name}' (ID: {sheet_id}) in spreadsheet {spreadsheet_id}.",
            )

        except HttpError as e:
            error_msg = f"Failed to create sheet: {e}"
            logger.error(f"❌ {error_msg}")
            return CreateSheetResponse(
                spreadsheetId=spreadsheet_id,
                sheetId=0,
                sheetName=sheet_name,
                success=False,
                message="",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error creating sheet: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return CreateSheetResponse(
                spreadsheetId=spreadsheet_id,
                sheetId=0,
                sheetName=sheet_name,
                success=False,
                message="",
                error=error_msg,
            )

    @mcp.tool(
        name="format_sheet_range",
        description='Apply comprehensive formatting to a range in Google Sheets with multiple formatting options in a single request - unified formatting tool that replaces format_sheet_cells, update_sheet_borders, add_conditional_formatting, and merge_cells. Colors are \'#RRGGBB\' or {"red": 0-1, "green": 0-1, "blue": 0-1}.',
        tags={"sheets", "format", "comprehensive", "unified", "batch", "google"},
        annotations={
            "title": "Unified Sheet Range Formatter",
            "readOnlyHint": False,
            "destructiveHint": False,
            # Not idempotent: conditional formatting rules are added (not replaced)
            # on every call, so repeat calls with conditional rules accumulate rules.
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    async def format_sheet_range(
        spreadsheet_id: str,
        sheet_id: int,
        range_start_row: int,
        range_end_row: int,
        range_start_col: int,
        range_end_col: int,
        # Cell formatting options (replaces format_sheet_cells)
        cell_format: Optional[Union[str, dict]] = None,
        # Individual cell format parameters for convenience
        bold: Optional[bool] = None,
        italic: Optional[bool] = None,
        font_size: Optional[int] = None,
        text_color: Optional[
            Union[str, dict]
        ] = None,  # {"red": 0.0-1.0, "green": 0.0-1.0, "blue": 0.0-1.0} or JSON string
        background_color: Optional[
            Union[str, dict]
        ] = None,  # {"red": 0.0-1.0, "green": 0.0-1.0, "blue": 0.0-1.0} or JSON string
        horizontal_alignment: Optional[str] = None,  # "LEFT", "CENTER", "RIGHT"
        vertical_alignment: Optional[str] = None,  # "TOP", "MIDDLE", "BOTTOM"
        number_format_type: Optional[
            str
        ] = None,  # "TEXT", "NUMBER", "PERCENT", "CURRENCY", "DATE", "TIME", "DATE_TIME", "SCIENTIFIC"
        number_format_pattern: Optional[str] = None,  # Custom pattern like "$#,##0.00"
        wrap_strategy: Optional[str] = None,  # "WRAP", "CLIP"
        text_rotation: Optional[int] = None,  # Angle in degrees (-90 to 90)
        # Border options (replaces update_sheet_borders)
        apply_borders: bool = False,
        border_style: Optional[
            str
        ] = None,  # "SOLID", "DASHED", "DOTTED", "SOLID_MEDIUM", "SOLID_THICK", "DOUBLE"
        border_color: Optional[
            Union[str, dict]
        ] = None,  # {"red": 0.0-1.0, "green": 0.0-1.0, "blue": 0.0-1.0} or JSON string
        border_positions: Optional[
            Union[str, dict]
        ] = None,  # {"top": True, "bottom": True, "left": True, "right": True, "inner_horizontal": False, "inner_vertical": False} or JSON string
        # Individual border position parameters for convenience
        top_border: Optional[bool] = None,
        bottom_border: Optional[bool] = None,
        left_border: Optional[bool] = None,
        right_border: Optional[bool] = None,
        inner_horizontal_border: Optional[bool] = None,
        inner_vertical_border: Optional[bool] = None,
        # Merge options (replaces merge_cells)
        merge_cells_option: Optional[
            str
        ] = None,  # "MERGE_ALL", "MERGE_ROWS", "MERGE_COLUMNS", "UNMERGE"
        # Conditional formatting options (replaces add_conditional_formatting)
        conditional_rules: Optional[List[dict]] = None,
        # Simple conditional formatting parameters for convenience
        condition_type: Optional[
            str
        ] = None,  # "NUMBER_GREATER", "NUMBER_LESS", "NUMBER_EQ", "TEXT_CONTAINS", "TEXT_EQ", "BLANK", "NOT_BLANK", "CUSTOM_FORMULA"
        condition_value: Optional[
            Union[str, float]
        ] = None,  # Value for comparison or formula
        condition_format_background_color: Optional[
            Union[str, dict]
        ] = None,  # Background color when condition is met or JSON string
        condition_format_text_color: Optional[
            Union[str, dict]
        ] = None,  # Text color when condition is met or JSON string
        condition_format_bold: Optional[
            bool
        ] = None,  # Make text bold when condition is met
        condition_format_italic: Optional[
            bool
        ] = None,  # Make text italic when condition is met
        # Column width
        column_width: Optional[int] = None,
        # Row height
        row_height: Optional[int] = None,
        # Freeze rows/columns
        freeze_rows: Optional[int] = None,
        freeze_columns: Optional[int] = None,
        user_google_email: UserGoogleEmailSheets = None,
    ) -> FormatRangeResponse:
        """
        Apply comprehensive formatting to a range in Google Sheets.
        This is a powerful tool that can apply multiple formatting operations in a single API call.

        Args:
            spreadsheet_id: The ID of the spreadsheet
            sheet_id: The sheet ID
            range_start_row: Starting row index (0-based)
            range_end_row: Ending row index (exclusive)
            range_start_col: Starting column index (0-based)
            range_end_col: Ending column index (exclusive)
            cell_format: Dictionary with cell formatting options like:
                {
                    "bold": True,
                    "italic": False,
                    "fontSize": 12,
                    "textColor": {"red": 0.0, "green": 0.0, "blue": 0.0},
                    "backgroundColor": {"red": 1.0, "green": 1.0, "blue": 1.0},
                    "horizontalAlignment": "CENTER",
                    "verticalAlignment": "MIDDLE",
                    "numberFormat": {"type": "CURRENCY", "pattern": "$#,##0.00"},
                    "wrapStrategy": "WRAP"
                }
            apply_borders: Whether to apply borders
            border_style: Style of borders ("SOLID", "DASHED", "DOTTED", etc.)
            border_positions: Which borders to apply
            merge_cells_option: Merge type if merging cells
            conditional_rules: List of conditional formatting rules
            column_width: Width in pixels for columns in range
            row_height: Height in pixels for rows in range
            freeze_rows: Number of rows to freeze from top
            freeze_columns: Number of columns to freeze from left
            user_google_email: User's Google email address

        Returns:
            FormatRangeResponse with details of all applied formatting
        """
        logger.info(
            f"[format_sheet_range] Applying comprehensive formatting to spreadsheet {spreadsheet_id}, sheet {sheet_id}"
        )

        try:
            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            requests = []
            formatting_details = {}

            # Parse JSON string parameters to dicts
            try:
                parsed_cell_format = (
                    _parse_json_dict(cell_format, "cell_format")
                    if cell_format
                    else None
                )
                parsed_text_color = (
                    _parse_color(text_color, "text_color") if text_color else None
                )
                parsed_background_color = (
                    _parse_color(background_color, "background_color")
                    if background_color
                    else None
                )
                parsed_border_color = (
                    _parse_color(border_color, "border_color") if border_color else None
                )
                parsed_border_positions = (
                    _parse_json_dict(border_positions, "border_positions")
                    if border_positions
                    else None
                )
                parsed_condition_bg_color = (
                    _parse_color(
                        condition_format_background_color,
                        "condition_format_background_color",
                    )
                    if condition_format_background_color
                    else None
                )
                parsed_condition_text_color = (
                    _parse_color(
                        condition_format_text_color, "condition_format_text_color"
                    )
                    if condition_format_text_color
                    else None
                )
            except ValueError as e:
                return FormatRangeResponse(
                    spreadsheetId=spreadsheet_id,
                    sheetId=sheet_id,
                    range="",
                    requestsApplied=0,
                    formattingDetails={},
                    success=False,
                    message="",
                    error=str(e),
                )

            # 1. Cell formatting (combining cell_format dict with convenience parameters)
            final_cell_format = {}
            fields = []

            # Start with cell_format dict if provided
            if parsed_cell_format:
                final_cell_format.update(parsed_cell_format)

            # Override with convenience parameters (they take precedence)
            text_format_updates = {}
            if bold is not None:
                text_format_updates["bold"] = bold
                fields.append("userEnteredFormat.textFormat.bold")
            if italic is not None:
                text_format_updates["italic"] = italic
                fields.append("userEnteredFormat.textFormat.italic")
            if font_size is not None:
                text_format_updates["fontSize"] = font_size
                fields.append("userEnteredFormat.textFormat.fontSize")
            if parsed_text_color is not None:
                text_format_updates["foregroundColor"] = parsed_text_color
                fields.append("userEnteredFormat.textFormat.foregroundColor")

            # Merge text format updates
            if text_format_updates:
                if "textFormat" not in final_cell_format:
                    final_cell_format["textFormat"] = {}
                final_cell_format["textFormat"].update(text_format_updates)

            # Other convenience parameters
            if parsed_background_color is not None:
                final_cell_format["backgroundColor"] = parsed_background_color
                fields.append("userEnteredFormat.backgroundColor")
            if horizontal_alignment is not None:
                final_cell_format["horizontalAlignment"] = horizontal_alignment
                fields.append("userEnteredFormat.horizontalAlignment")
            if vertical_alignment is not None:
                final_cell_format["verticalAlignment"] = vertical_alignment
                fields.append("userEnteredFormat.verticalAlignment")
            if wrap_strategy is not None:
                final_cell_format["wrapStrategy"] = wrap_strategy
                fields.append("userEnteredFormat.wrapStrategy")
            if text_rotation is not None:
                final_cell_format["textRotation"] = {"angle": text_rotation}
                fields.append("userEnteredFormat.textRotation")
            # Number format - both type and pattern must be provided together
            if number_format_type and number_format_pattern:
                number_format = {
                    "type": number_format_type,
                    "pattern": number_format_pattern,
                }
                fields.append("userEnteredFormat.numberFormat.type")
                fields.append("userEnteredFormat.numberFormat.pattern")
                final_cell_format["numberFormat"] = number_format
            elif number_format_type or number_format_pattern:
                # Return error if only one is provided
                return FormatRangeResponse(
                    spreadsheetId=spreadsheet_id,
                    sheetId=sheet_id,
                    range="",
                    requestsApplied=0,
                    formattingDetails={},
                    success=False,
                    message="",
                    error="Both number_format_type and number_format_pattern must be provided together, or neither.",
                )

            # Create cell format request if we have any formatting
            if final_cell_format and fields:
                cell_format_request = {}

                # Build text format
                if "textFormat" in final_cell_format:
                    cell_format_request["textFormat"] = final_cell_format["textFormat"]

                # Other properties
                for prop in [
                    "backgroundColor",
                    "horizontalAlignment",
                    "verticalAlignment",
                    "numberFormat",
                    "wrapStrategy",
                    "textRotation",
                ]:
                    if prop in final_cell_format:
                        cell_format_request[prop] = final_cell_format[prop]

                requests.append(
                    {
                        "repeatCell": {
                            "range": {
                                "sheetId": sheet_id,
                                "startRowIndex": range_start_row,
                                "endRowIndex": range_end_row,
                                "startColumnIndex": range_start_col,
                                "endColumnIndex": range_end_col,
                            },
                            "cell": {"userEnteredFormat": cell_format_request},
                            "fields": ",".join(fields),
                        }
                    }
                )
                formatting_details["cellFormat"] = final_cell_format

            # 2. Borders (combining border_positions dict with convenience parameters)
            if apply_borders:
                final_border_style = border_style or "SOLID"
                final_border_color = parsed_border_color or {
                    "red": 0.0,
                    "green": 0.0,
                    "blue": 0.0,
                }

                # Determine border positions
                final_border_positions = {}
                if parsed_border_positions:
                    final_border_positions = parsed_border_positions.copy()

                # Override with convenience parameters
                if top_border is not None:
                    final_border_positions["top"] = top_border
                if bottom_border is not None:
                    final_border_positions["bottom"] = bottom_border
                if left_border is not None:
                    final_border_positions["left"] = left_border
                if right_border is not None:
                    final_border_positions["right"] = right_border
                if inner_horizontal_border is not None:
                    final_border_positions["innerHorizontal"] = inner_horizontal_border
                if inner_vertical_border is not None:
                    final_border_positions["innerVertical"] = inner_vertical_border

                # Default to all borders if none specified
                if not final_border_positions:
                    final_border_positions = {
                        "top": True,
                        "bottom": True,
                        "left": True,
                        "right": True,
                    }

                border = {"style": final_border_style, "color": final_border_color}

                border_request = {
                    "updateBorders": {
                        "range": {
                            "sheetId": sheet_id,
                            "startRowIndex": range_start_row,
                            "endRowIndex": range_end_row,
                            "startColumnIndex": range_start_col,
                            "endColumnIndex": range_end_col,
                        }
                    }
                }

                for position, apply in final_border_positions.items():
                    if apply:
                        border_request["updateBorders"][position] = border

                requests.append(border_request)
                formatting_details["borders"] = {
                    "style": final_border_style,
                    "color": final_border_color,
                    "positions": final_border_positions,
                }

            # 3. Merge / unmerge cells
            if merge_cells_option:
                merge_range = {
                    "sheetId": sheet_id,
                    "startRowIndex": range_start_row,
                    "endRowIndex": range_end_row,
                    "startColumnIndex": range_start_col,
                    "endColumnIndex": range_end_col,
                }
                if merge_cells_option == "UNMERGE":
                    # The API has no "UNMERGE" mergeType; unmerging is its own request.
                    requests.append({"unmergeCells": {"range": merge_range}})
                elif merge_cells_option in (
                    "MERGE_ALL",
                    "MERGE_ROWS",
                    "MERGE_COLUMNS",
                ):
                    requests.append(
                        {
                            "mergeCells": {
                                "range": merge_range,
                                "mergeType": merge_cells_option,
                            }
                        }
                    )
                else:
                    return FormatRangeResponse(
                        spreadsheetId=spreadsheet_id,
                        sheetId=sheet_id,
                        range="",
                        requestsApplied=0,
                        formattingDetails={},
                        success=False,
                        message="",
                        error=f"Invalid merge_cells_option '{merge_cells_option}'. Must be one of: MERGE_ALL, MERGE_ROWS, MERGE_COLUMNS, UNMERGE.",
                    )
                formatting_details["merge"] = merge_cells_option

            # 4. Column width
            if column_width is not None:
                requests.append(
                    {
                        "updateDimensionProperties": {
                            "range": {
                                "sheetId": sheet_id,
                                "dimension": "COLUMNS",
                                "startIndex": range_start_col,
                                "endIndex": range_end_col,
                            },
                            "properties": {"pixelSize": column_width},
                            "fields": "pixelSize",
                        }
                    }
                )
                formatting_details["columnWidth"] = column_width

            # 5. Row height
            if row_height is not None:
                requests.append(
                    {
                        "updateDimensionProperties": {
                            "range": {
                                "sheetId": sheet_id,
                                "dimension": "ROWS",
                                "startIndex": range_start_row,
                                "endIndex": range_end_row,
                            },
                            "properties": {"pixelSize": row_height},
                            "fields": "pixelSize",
                        }
                    }
                )
                formatting_details["rowHeight"] = row_height

            # 6. Conditional formatting (combining conditional_rules with convenience parameters)
            final_conditional_rules = []
            if conditional_rules:
                final_conditional_rules.extend(conditional_rules)

            # Add simple conditional rule from convenience parameters
            if condition_type:
                condition = {}
                if condition_type in ["NUMBER_GREATER", "NUMBER_LESS", "NUMBER_EQ"]:
                    if condition_value is not None:
                        condition = {
                            "type": condition_type,
                            "values": [{"userEnteredValue": str(condition_value)}],
                        }
                elif condition_type in ["TEXT_CONTAINS", "TEXT_EQ"]:
                    if condition_value is not None:
                        condition = {
                            "type": condition_type,
                            "values": [{"userEnteredValue": str(condition_value)}],
                        }
                elif condition_type == "CUSTOM_FORMULA":
                    if condition_value is not None:
                        condition = {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": str(condition_value)}],
                        }
                elif condition_type in ["BLANK", "NOT_BLANK"]:
                    condition = {"type": condition_type}

                if condition:
                    # Build format for condition
                    format_dict = {}
                    if parsed_condition_bg_color:
                        format_dict["backgroundColor"] = parsed_condition_bg_color
                    if (
                        parsed_condition_text_color
                        or condition_format_bold is not None
                        or condition_format_italic is not None
                    ):
                        text_format = {}
                        if parsed_condition_text_color:
                            text_format["foregroundColor"] = parsed_condition_text_color
                        if condition_format_bold is not None:
                            text_format["bold"] = condition_format_bold
                        if condition_format_italic is not None:
                            text_format["italic"] = condition_format_italic
                        format_dict["textFormat"] = text_format

                    rule = {
                        "ranges": [
                            {
                                "sheetId": sheet_id,
                                "startRowIndex": range_start_row,
                                "endRowIndex": range_end_row,
                                "startColumnIndex": range_start_col,
                                "endColumnIndex": range_end_col,
                            }
                        ],
                        "booleanRule": {"condition": condition, "format": format_dict},
                    }
                    final_conditional_rules.append(rule)

            # Add conditional formatting rules
            for rule in final_conditional_rules:
                requests.append(
                    {
                        "addConditionalFormatRule": {
                            "rule": rule,
                            "index": 0,  # Add at the beginning (highest priority)
                        }
                    }
                )

            if final_conditional_rules:
                formatting_details["conditionalFormatting"] = len(
                    final_conditional_rules
                )

            # 7. Freeze rows/columns
            if freeze_rows is not None or freeze_columns is not None:
                grid_properties = {}
                if freeze_rows is not None:
                    grid_properties["frozenRowCount"] = freeze_rows
                if freeze_columns is not None:
                    grid_properties["frozenColumnCount"] = freeze_columns

                requests.append(
                    {
                        "updateSheetProperties": {
                            "properties": {
                                "sheetId": sheet_id,
                                "gridProperties": grid_properties,
                            },
                            "fields": ",".join(
                                [f"gridProperties.{k}" for k in grid_properties.keys()]
                            ),
                        }
                    }
                )
                formatting_details["freeze"] = {
                    "rows": freeze_rows,
                    "columns": freeze_columns,
                }

            # Execute all requests
            if requests:
                body = {"requests": requests}
                response = await asyncio.to_thread(
                    sheets_service.spreadsheets()
                    .batchUpdate(spreadsheetId=spreadsheet_id, body=body)
                    .execute
                )

                range_str = f"R{range_start_row + 1}C{range_start_col + 1}:R{range_end_row}C{range_end_col}"

                logger.info(
                    f"Successfully applied {len(requests)} formatting operations to range {range_str}"
                )
                return FormatRangeResponse(
                    spreadsheetId=spreadsheet_id,
                    sheetId=sheet_id,
                    range=range_str,
                    requestsApplied=len(requests),
                    formattingDetails=formatting_details,
                    success=True,
                    message=f"Successfully applied {len(requests)} formatting operations to range {range_str}",
                )
            else:
                return FormatRangeResponse(
                    spreadsheetId=spreadsheet_id,
                    sheetId=sheet_id,
                    range="",
                    requestsApplied=0,
                    formattingDetails={},
                    success=False,
                    message="No formatting options provided",
                )

        except HttpError as e:
            error_msg = f"Failed to apply comprehensive formatting: {e}"
            logger.error(f"❌ {error_msg}")
            return FormatRangeResponse(
                spreadsheetId=spreadsheet_id,
                sheetId=sheet_id,
                range="",
                requestsApplied=0,
                formattingDetails={},
                success=False,
                message="",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error applying comprehensive formatting: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return FormatRangeResponse(
                spreadsheetId=spreadsheet_id,
                sheetId=sheet_id,
                range="",
                requestsApplied=0,
                formattingDetails={},
                success=False,
                message="",
                error=error_msg,
            )

    @mcp.tool(
        name="batch_update_sheet",
        description=(
            "Apply raw Google Sheets batchUpdate requests to a spreadsheet - escape hatch that unlocks the "
            "full Sheets API Request surface not covered by other tools: charts (addChart), data validation "
            "dropdowns (setDataValidation), protected/banded/named ranges, unmergeCells, "
            "delete/duplicate/rename sheets, sortRange, findReplace, autoResizeDimensions, "
            "insert/delete rows and columns, row/column grouping, filter views, slicers, and more. "
            "Accepts a list of Request objects exactly as documented in the Sheets API batchUpdate reference; "
            "up to 100 requests execute atomically in one API call."
        ),
        tags={
            "sheets",
            "batch",
            "raw",
            "charts",
            "validation",
            "escape-hatch",
            "google",
        },
        annotations={
            "title": "Batch Update Spreadsheet (Raw Requests)",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    async def batch_update_sheet(
        spreadsheet_id: str,
        requests: Annotated[
            Union[str, List[dict]],
            Field(
                description=(
                    "List of raw Sheets API Request objects (or a JSON string of that list). Each item is a "
                    'single-key dict naming the request type, e.g. {"addChart": {...}}, '
                    '{"setDataValidation": {"range": {...}, "rule": {"condition": {"type": "ONE_OF_LIST", '
                    '"values": [{"userEnteredValue": "Active"}]}, "showCustomUi": true}}}, '
                    '{"deleteSheet": {"sheetId": 123}}. Requests are applied atomically and in order.'
                ),
            ),
        ],
        user_google_email: UserGoogleEmailSheets = None,
    ) -> BatchUpdateSheetResponse:
        """
        Applies raw batchUpdate requests to a spreadsheet.

        Args:
            spreadsheet_id (str): The ID of the spreadsheet. Required.
            requests (Union[str, List[dict]]): List of raw Sheets API Request objects, or a JSON string of that list. Required.
            user_google_email (str): The user's Google email address. Auto-injected by middleware if not provided.

        Returns:
            BatchUpdateSheetResponse: Structured response including per-request replies (e.g. created chart/sheet IDs).
        """
        logger.info(
            f"[batch_update_sheet] Invoked. Email: '{user_google_email}', Spreadsheet: {spreadsheet_id}"
        )

        try:
            try:
                parsed_requests = _parse_json_list(requests, "requests")
            except ValueError as e:
                return BatchUpdateSheetResponse(
                    spreadsheetId=spreadsheet_id,
                    requestCount=0,
                    success=False,
                    message="",
                    error=str(e),
                )

            if not parsed_requests or not all(
                isinstance(req, dict) for req in parsed_requests
            ):
                return BatchUpdateSheetResponse(
                    spreadsheetId=spreadsheet_id,
                    requestCount=0,
                    success=False,
                    message="",
                    error="'requests' must be a non-empty list of Request objects (dicts).",
                )

            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            response = await asyncio.to_thread(
                sheets_service.spreadsheets()
                .batchUpdate(
                    spreadsheetId=spreadsheet_id,
                    body={"requests": parsed_requests},
                )
                .execute
            )

            replies = response.get("replies", [])

            logger.info(
                f"Successfully applied {len(parsed_requests)} batchUpdate requests for {user_google_email}."
            )

            return BatchUpdateSheetResponse(
                spreadsheetId=spreadsheet_id,
                requestCount=len(parsed_requests),
                replies=replies,
                success=True,
                message=f"Successfully applied {len(parsed_requests)} requests to spreadsheet {spreadsheet_id}.",
            )

        except HttpError as e:
            error_msg = f"Failed to apply batch update: {e}"
            logger.error(f"❌ {error_msg}")
            return BatchUpdateSheetResponse(
                spreadsheetId=spreadsheet_id,
                requestCount=0,
                success=False,
                message="",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error applying batch update: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return BatchUpdateSheetResponse(
                spreadsheetId=spreadsheet_id,
                requestCount=0,
                success=False,
                message="",
                error=error_msg,
            )

    @mcp.tool(
        name="batch_modify_sheet_values",
        description=(
            "Write values to multiple ranges of a Google Sheet in a single API call, and/or clear multiple "
            "ranges - the batch counterpart to modify_sheet_values for multi-range workloads"
        ),
        tags={"sheets", "write", "batch", "clear", "google"},
        annotations={
            "title": "Batch Modify Sheet Values",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    )
    async def batch_modify_sheet_values(
        spreadsheet_id: str,
        data: Annotated[
            Optional[Union[str, List[dict]]],
            Field(
                default=None,
                description=(
                    "List of write payloads (or a JSON string of that list), each "
                    '{"range": "Sheet1!A1:B2", "values": [["a", 1], ["b", 2]]}. Cells may be strings, '
                    "numbers, booleans, or null. All ranges are written in one API call."
                ),
            ),
        ] = None,
        value_input_option: Annotated[
            str,
            Field(
                default="USER_ENTERED",
                description="How to interpret input values: 'RAW' (values not parsed) or 'USER_ENTERED' (values parsed as if typed by user)",
            ),
        ] = "USER_ENTERED",
        clear_ranges: Annotated[
            Optional[Union[str, List[str]]],
            Field(
                default=None,
                description='List of ranges to clear (or a JSON string of that list), e.g. ["Sheet1!A1:B2", "Sheet2!C:C"]. Cleared before any writes.',
            ),
        ] = None,
        user_google_email: UserGoogleEmailSheets = None,
    ) -> BatchModifyValuesResponse:
        """
        Writes values to multiple ranges and/or clears multiple ranges in single batched API calls.

        Args:
            spreadsheet_id (str): The ID of the spreadsheet. Required.
            data (Optional[Union[str, List[dict]]]): List of {"range": ..., "values": [[...]]} write payloads. Can be Python list or JSON string.
            value_input_option (str): How to interpret input values ("RAW" or "USER_ENTERED"). Defaults to "USER_ENTERED".
            clear_ranges (Optional[Union[str, List[str]]]): Ranges to clear (before writes). Can be Python list or JSON string.
            user_google_email (str): The user's Google email address. Auto-injected by middleware if not provided.

        Returns:
            BatchModifyValuesResponse: Structured response with totals across all ranges.
        """
        logger.info(
            f"[batch_modify_sheet_values] Invoked. Email: '{user_google_email}', Spreadsheet: {spreadsheet_id}"
        )

        try:
            try:
                parsed_data = _parse_json_list(data, "data") if data else None
                parsed_clear_ranges = (
                    _parse_json_list(clear_ranges, "clear_ranges")
                    if clear_ranges
                    else None
                )
            except ValueError as e:
                return BatchModifyValuesResponse(
                    spreadsheetId=spreadsheet_id,
                    success=False,
                    message="",
                    error=str(e),
                )

            if not parsed_data and not parsed_clear_ranges:
                return BatchModifyValuesResponse(
                    spreadsheetId=spreadsheet_id,
                    success=False,
                    message="",
                    error="Either 'data' or 'clear_ranges' must be provided.",
                )

            if parsed_data:
                for entry in parsed_data:
                    if (
                        not isinstance(entry, dict)
                        or "range" not in entry
                        or not isinstance(entry.get("values"), list)
                    ):
                        return BatchModifyValuesResponse(
                            spreadsheetId=spreadsheet_id,
                            success=False,
                            message="",
                            error='Each data entry must be a dict with "range" and "values" keys.',
                        )
                    validation_error = _validate_2d_values(entry["values"])
                    if validation_error:
                        return BatchModifyValuesResponse(
                            spreadsheetId=spreadsheet_id,
                            success=False,
                            message="",
                            error=f"Invalid values for range '{entry['range']}': {validation_error}",
                        )

            if parsed_clear_ranges and not all(
                isinstance(r, str) for r in parsed_clear_ranges
            ):
                return BatchModifyValuesResponse(
                    spreadsheetId=spreadsheet_id,
                    success=False,
                    message="",
                    error="'clear_ranges' must be a list of A1-notation range strings.",
                )

            sheets_service = await _get_sheets_service_with_fallback(user_google_email)

            cleared: Optional[List[str]] = None
            if parsed_clear_ranges:
                clear_result = await asyncio.to_thread(
                    sheets_service.spreadsheets()
                    .values()
                    .batchClear(
                        spreadsheetId=spreadsheet_id,
                        body={"ranges": parsed_clear_ranges},
                    )
                    .execute
                )
                cleared = clear_result.get("clearedRanges", parsed_clear_ranges)

            total_updated_cells: Optional[int] = None
            total_updated_ranges: Optional[int] = None
            if parsed_data:
                write_result = await asyncio.to_thread(
                    sheets_service.spreadsheets()
                    .values()
                    .batchUpdate(
                        spreadsheetId=spreadsheet_id,
                        body={
                            "valueInputOption": value_input_option,
                            "data": [
                                {
                                    "range": entry["range"],
                                    "values": entry["values"],
                                }
                                for entry in parsed_data
                            ],
                        },
                    )
                    .execute
                )
                total_updated_cells = write_result.get("totalUpdatedCells", 0)
                total_updated_ranges = len(write_result.get("responses", parsed_data))

            parts = []
            if cleared:
                parts.append(f"cleared {len(cleared)} ranges")
            if parsed_data:
                parts.append(
                    f"updated {total_updated_cells} cells across {total_updated_ranges} ranges"
                )

            message = (
                f"Successfully {' and '.join(parts)} in spreadsheet {spreadsheet_id}."
            )
            logger.info(f"[batch_modify_sheet_values] {message}")

            return BatchModifyValuesResponse(
                spreadsheetId=spreadsheet_id,
                totalUpdatedCells=total_updated_cells,
                totalUpdatedRanges=total_updated_ranges,
                clearedRanges=cleared,
                success=True,
                message=message,
            )

        except HttpError as e:
            error_msg = f"Failed to batch modify sheet values: {e}"
            logger.error(f"❌ {error_msg}")
            return BatchModifyValuesResponse(
                spreadsheetId=spreadsheet_id,
                success=False,
                message="",
                error=error_msg,
            )
        except Exception as e:
            error_msg = f"Unexpected error batch modifying sheet values: {str(e)}"
            logger.error(f"❌ {error_msg}")
            return BatchModifyValuesResponse(
                spreadsheetId=spreadsheet_id,
                success=False,
                message="",
                error=error_msg,
            )

    logger.info("✅ Google Sheets tools setup complete")
