"""
Confluence REST API v1 implementation for Server/Data Center.

Copyright 2022-2026, Levente Hunyadi

:see: https://github.com/hunyadi/md2conf
"""

import datetime
import io
import logging
import mimetypes
import random
import time
import typing
from pathlib import Path
from typing import Any, TypeVar, overload

import requests

from .api import (
    ConfluenceAttachment,
    ConfluenceContentProperty,
    ConfluenceContentVersion,
    ConfluenceIdentifiedContentProperty,
    ConfluenceIdentifiedLabel,
    ConfluenceLabel,
    ConfluenceLegacyType,
    ConfluencePage,
    ConfluencePageBody,
    ConfluencePageParentContentType,
    ConfluencePageProperties,
    ConfluencePageStorage,
    ConfluenceRepresentation,
    ConfluenceStatus,
    ConfluenceUpdateAttachmentRequest,
    ConfluenceVersionedContentProperty,
    build_url,
)
from .environment import ArgumentError, ConfluenceError, PageError
from .metadata import ConfluenceSiteMetadata
from .serializer import JsonType, json_to_object, object_to_json_payload

T = TypeVar("T")

LOGGER = logging.getLogger(__name__)


class ConfluenceV1Session:
    """
    Represents an active connection to a Confluence server using REST API v1.

    This class is designed for Confluence Server/Data Center environments that
    do not support the v2 API endpoints.
    """

    session: requests.Session
    api_url: str
    site: ConfluenceSiteMetadata

    _space_id_to_key: dict[str, str]
    _space_key_to_id: dict[str, str]

    def __init__(
        self,
        session: requests.Session,
        *,
        domain: str | None,
        base_path: str | None,
        space_key: str | None,
    ) -> None:
        self.session = session
        self._space_id_to_key = {}
        self._space_key_to_id = {}

        if not domain:
            raise ArgumentError("Confluence domain is required for v1 API")
        if not base_path:
            base_path = "/wiki/"

        self.api_url = f"https://{domain}{base_path}"
        self.site = ConfluenceSiteMetadata(domain, base_path, space_key)

        LOGGER.info("Configured Confluence REST API v1 URL: %s", self.api_url)

    def close(self) -> None:
        self.session.close()
        self.session = requests.Session()

    def _build_url(self, path: str, query: dict[str, str] | None = None) -> str:
        """
        Builds a full URL for invoking the Confluence v1 API.

        :param path: Path of API endpoint to invoke.
        :param query: Query parameters to pass to the API endpoint.
        :returns: A full URL.
        """
        base_url = f"{self.api_url}rest/api{path}"
        return build_url(base_url, query)

    def _get(self, path: str, response_type: type[T], *, query: dict[str, str] | None = None) -> T:
        "Executes an HTTP GET request via Confluence v1 API."

        url = self._build_url(path, query)
        response = self.session.get(url, headers={"Accept": "application/json"}, verify=True)
        if response.text:
            LOGGER.debug("Received HTTP payload:\n%s", response.text)
        response.raise_for_status()
        return json_to_object(response_type, response.json())

    def _get_raw(self, path: str, *, query: dict[str, str] | None = None) -> dict[str, Any]:
        "Executes an HTTP GET request and returns raw JSON."

        url = self._build_url(path, query)
        response = self.session.get(url, headers={"Accept": "application/json"}, verify=True)
        if response.text:
            LOGGER.debug("Received HTTP payload:\n%s", response.text)
        response.raise_for_status()
        return typing.cast(dict[str, Any], response.json())

    def _post(self, path: str, body: Any, response_type: type[T] | None) -> T | None:
        "Creates a new object via Confluence v1 REST API."

        url = self._build_url(path)
        headers = {"Content-Type": "application/json"}
        if response_type is not None:
            headers["Accept"] = "application/json"
        data = object_to_json_payload(body)
        response = self.session.post(url, data=data, headers=headers, verify=True)
        if response.text:
            LOGGER.debug("Received HTTP payload:\n%s", response.text)
        response.raise_for_status()
        if response_type is None:
            return None
        return json_to_object(response_type, response.json())

    def _put(self, path: str, body: Any, response_type: type[T] | None) -> T | None:
        "Updates an existing object via Confluence v1 REST API."

        url = self._build_url(path)
        headers = {"Content-Type": "application/json"}
        if response_type is not None:
            headers["Accept"] = "application/json"
        data = object_to_json_payload(body)
        response = self.session.put(url, data=data, headers=headers, verify=True)
        if response.text:
            LOGGER.debug("Received HTTP payload:\n%s", response.text)
        response.raise_for_status()
        if response_type is None:
            return None
        return json_to_object(response_type, response.json())

    def _fetch_paginated(self, path: str, query: dict[str, str] | None = None) -> list[JsonType]:
        "Retrieves all results of a REST API v1 paginated result-set."

        items: list[JsonType] = []
        start = 0
        limit = 25

        while True:
            q = dict(query) if query else {}
            q["start"] = str(start)
            q["limit"] = str(limit)

            url = self._build_url(path, q)
            response = self.session.get(url, headers={"Accept": "application/json"}, verify=True)
            response.raise_for_status()

            payload = typing.cast(dict[str, JsonType], response.json())
            results = typing.cast(list[JsonType], payload.get("results", []))
            items.extend(results)

            size = typing.cast(int, payload.get("size", 0))
            if size < limit:
                break
            start += limit

        return items

    def _get_space_by_key(self, space_key: str) -> dict[str, Any]:
        "Retrieves space information by space key."
        path = f"/space/{space_key}"
        return self._get_raw(path)

    def space_id_to_key(self, id: str) -> str:
        "Finds the Confluence space key for a space ID."

        key = self._space_id_to_key.get(id)
        if key is None:
            # In v1 API, we need to query spaces and find the one with matching ID
            # Since v1 doesn't have a direct ID lookup, we'll iterate through known spaces
            # or use the cached mapping
            raise ConfluenceError(f"space key not found for id: {id}")
        return key

    def space_key_to_id(self, key: str) -> str:
        "Finds the Confluence space ID for a space key."

        id = self._space_key_to_id.get(key)
        if id is None:
            data = self._get_space_by_key(key)
            id = str(data["id"])
            self._space_key_to_id[key] = id
            self._space_id_to_key[id] = key
        return id

    @overload
    def get_space_id(self, *, space_id: str | None = None) -> str | None: ...

    @overload
    def get_space_id(self, *, space_key: str | None = None) -> str | None: ...

    def get_space_id(self, *, space_id: str | None = None, space_key: str | None = None) -> str | None:
        return self._get_space_id(space_id=space_id, space_key=space_key)

    def _get_space_id(self, *, space_id: str | None = None, space_key: str | None = None) -> str | None:
        """
        Coalesces a space ID or space key into a space ID, accounting for site default.
        """

        if space_id is not None and space_key is not None:
            raise ConfluenceError("either space ID or space key is required; not both")

        if space_id is not None:
            return space_id

        space_key = space_key or self.site.space_key
        if space_key is not None:
            return self.space_key_to_id(space_key)

        return None

    def get_homepage_id(self, space_id: str) -> str:
        """
        Returns the page ID corresponding to the space home page.
        """
        # First we need to get the space key from the space ID
        space_key = self.space_id_to_key(space_id)
        data = self._get_space_by_key(space_key)
        # In v1, the homepage is in _expandable or we need to expand it
        homepage = data.get("homepage") or data.get("_expandable", {}).get("homepage")
        if isinstance(homepage, dict):
            return str(homepage["id"])
        # If homepage is a link, we need to fetch with expansion
        data = self._get_raw(f"/space/{space_key}", query={"expand": "homepage"})
        return str(data["homepage"]["id"])

    def _parse_v1_page(self, data: dict[str, Any]) -> ConfluencePage:
        """
        Parses a v1 API page response into a ConfluencePage object.
        """
        version_data = data.get("version", {})
        space_data = data.get("space", {})
        body_data = data.get("body", {})
        storage_data = body_data.get("storage", {})
        ancestors = data.get("ancestors", [])

        # Get parent ID from ancestors (last ancestor is immediate parent)
        parent_id = str(ancestors[-1]["id"]) if ancestors else None

        # Parse created date
        created_str = version_data.get("when") or data.get("history", {}).get("createdDate")
        created_at = datetime.datetime.now(datetime.timezone.utc)
        if created_str:
            try:
                created_at = datetime.datetime.fromisoformat(created_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass

        # Get space ID (v1 uses numeric IDs)
        space_id = str(space_data.get("id", ""))

        # Cache space key to ID mapping
        space_key = space_data.get("key", "")
        if space_id and space_key:
            self._space_key_to_id[space_key] = space_id
            self._space_id_to_key[space_id] = space_key

        return ConfluencePage(
            id=str(data["id"]),
            status=ConfluenceStatus.CURRENT,
            title=data.get("title", ""),
            spaceId=space_id,
            parentId=parent_id,
            parentType=ConfluencePageParentContentType.PAGE if parent_id else None,
            position=None,
            authorId=version_data.get("by", {}).get("accountId", ""),
            ownerId=version_data.get("by", {}).get("accountId", ""),
            lastOwnerId=None,
            createdAt=created_at,
            version=ConfluenceContentVersion(
                number=version_data.get("number", 1),
                minorEdit=version_data.get("minorEdit", False),
                message=version_data.get("message"),
            ),
            body=ConfluencePageBody(
                storage=ConfluencePageStorage(
                    representation=ConfluenceRepresentation.STORAGE,
                    value=storage_data.get("value", ""),
                )
            ),
        )

    def _parse_v1_page_properties(self, data: dict[str, Any]) -> ConfluencePageProperties:
        """
        Parses a v1 API page response into a ConfluencePageProperties object.
        """
        version_data = data.get("version", {})
        space_data = data.get("space", {})
        ancestors = data.get("ancestors", [])

        parent_id = str(ancestors[-1]["id"]) if ancestors else None

        created_str = version_data.get("when") or data.get("history", {}).get("createdDate")
        created_at = datetime.datetime.now(datetime.timezone.utc)
        if created_str:
            try:
                created_at = datetime.datetime.fromisoformat(created_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass

        space_id = str(space_data.get("id", ""))
        space_key = space_data.get("key", "")
        if space_id and space_key:
            self._space_key_to_id[space_key] = space_id
            self._space_id_to_key[space_id] = space_key

        return ConfluencePageProperties(
            id=str(data["id"]),
            status=ConfluenceStatus.CURRENT,
            title=data.get("title", ""),
            spaceId=space_id,
            parentId=parent_id,
            parentType=ConfluencePageParentContentType.PAGE if parent_id else None,
            position=None,
            authorId=version_data.get("by", {}).get("accountId", ""),
            ownerId=version_data.get("by", {}).get("accountId", ""),
            lastOwnerId=None,
            createdAt=created_at,
            version=ConfluenceContentVersion(
                number=version_data.get("number", 1),
                minorEdit=version_data.get("minorEdit", False),
                message=version_data.get("message"),
            ),
        )

    def get_attachment_by_name(self, page_id: str, filename: str) -> ConfluenceAttachment:
        """
        Retrieves a Confluence page attachment by an unprefixed file name.
        """
        path = f"/content/{page_id}/child/attachment"
        data = self._get_raw(path, query={"filename": filename, "expand": "version"})

        results = data.get("results", [])
        if len(results) != 1:
            raise ConfluenceError(f"no such attachment on page {page_id}: {filename}")

        att = results[0]
        version_data = att.get("version", {})

        # Parse created date
        created_str = version_data.get("when")
        created_at = datetime.datetime.now(datetime.timezone.utc)
        if created_str:
            try:
                created_at = datetime.datetime.fromisoformat(created_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass

        # Get download link
        links = att.get("_links", {})
        download_link = links.get("download", "")

        # Get extensions for file info
        extensions = att.get("extensions", {})

        return ConfluenceAttachment(
            id=att["id"],
            status=ConfluenceStatus.CURRENT,
            title=att.get("title"),
            createdAt=created_at,
            pageId=page_id,
            mediaType=extensions.get("mediaType", "application/octet-stream"),
            mediaTypeDescription=extensions.get("mediaTypeDescription"),
            comment=extensions.get("comment"),
            fileId=att["id"],
            fileSize=extensions.get("fileSize", 0),
            webuiLink=links.get("webui", ""),
            downloadLink=download_link,
            version=ConfluenceContentVersion(
                number=version_data.get("number", 1),
                minorEdit=version_data.get("minorEdit", False),
            ),
        )

    def upload_attachment(
        self,
        page_id: str,
        attachment_name: str,
        *,
        attachment_path: Path | None = None,
        raw_data: bytes | None = None,
        content_type: str | None = None,
        comment: str | None = None,
        force: bool = False,
    ) -> None:
        """
        Uploads a new attachment to a Confluence page.
        """

        if attachment_path is None and raw_data is None:
            raise ArgumentError("required: `attachment_path` or `raw_data`")

        if attachment_path is not None and raw_data is not None:
            raise ArgumentError("expected: either `attachment_path` or `raw_data`")

        if content_type is None:
            if attachment_path is not None:
                name = str(attachment_path)
            else:
                name = attachment_name
            content_type, _ = mimetypes.guess_type(name, strict=True)

            if content_type is None:
                content_type = "application/octet-stream"

        if attachment_path is not None and not attachment_path.is_file():
            raise PageError(f"file not found: {attachment_path}")

        try:
            attachment = self.get_attachment_by_name(page_id, attachment_name)

            if attachment_path is not None:
                if not force and attachment.fileSize == attachment_path.stat().st_size:
                    LOGGER.info("Up-to-date attachment: %s", attachment_name)
                    return
            elif raw_data is not None:
                if not force and attachment.fileSize == len(raw_data):
                    LOGGER.info("Up-to-date embedded file: %s", attachment_name)
                    return
            else:
                raise NotImplementedError("parameter match not exhaustive")

            id = attachment.id.removeprefix("att")
            path = f"/content/{page_id}/child/attachment/{id}/data"

        except ConfluenceError:
            path = f"/content/{page_id}/child/attachment"

        url = self._build_url(path)

        if attachment_path is not None:
            with open(attachment_path, "rb") as attachment_file:
                file_to_upload: dict[str, tuple[str | None, Any, str, dict[str, str]]] = {
                    "comment": (
                        None,
                        comment,
                        "text/plain; charset=utf-8",
                        {},
                    ),
                    "file": (
                        attachment_name,
                        attachment_file,
                        content_type,
                        {"Expires": "0"},
                    ),
                }
                LOGGER.info("Uploading attachment: %s", attachment_name)
                response = self.session.post(
                    url,
                    files=file_to_upload,
                    headers={
                        "X-Atlassian-Token": "no-check",
                        "Accept": "application/json",
                    },
                    verify=True,
                )
        elif raw_data is not None:
            LOGGER.info("Uploading raw data: %s", attachment_name)

            raw_file = io.BytesIO(raw_data)
            raw_file.name = attachment_name
            file_to_upload = {
                "comment": (
                    None,
                    comment,
                    "text/plain; charset=utf-8",
                    {},
                ),
                "file": (
                    attachment_name,
                    raw_file,
                    content_type,
                    {"Expires": "0"},
                ),
            }
            response = self.session.post(
                url,
                files=file_to_upload,
                headers={
                    "X-Atlassian-Token": "no-check",
                    "Accept": "application/json",
                },
                verify=True,
            )
        else:
            raise NotImplementedError("parameter match not exhaustive")

        response.raise_for_status()
        data = response.json()

        if "results" in data:
            result = data["results"][0]
        else:
            result = data

        attachment_id = result["id"]
        version = result["version"]["number"] + 1

        self._update_attachment(page_id, attachment_id, version, attachment_name)

    def _update_attachment(self, page_id: str, attachment_id: str, version: int, attachment_title: str) -> None:
        id = attachment_id.removeprefix("att")
        path = f"/content/{page_id}/child/attachment/{id}"
        request = ConfluenceUpdateAttachmentRequest(
            id=attachment_id,
            type=ConfluenceLegacyType.ATTACHMENT,
            status=ConfluenceStatus.CURRENT,
            title=attachment_title,
            version=ConfluenceContentVersion(number=version, minorEdit=True),
        )

        LOGGER.info("Updating attachment: %s", attachment_id)
        self._put(path, request, None)

    def get_page_properties_by_title(
        self, title: str, *, space_id: str | None = None, space_key: str | None = None
    ) -> ConfluencePageProperties:
        """
        Looks up a Confluence wiki page by title.
        """

        LOGGER.info("Looking up page with title: %s", title)

        # Resolve space key
        if space_id is not None and space_key is None:
            space_key = self.space_id_to_key(space_id)
        elif space_key is None:
            space_key = self.site.space_key

        if not space_key:
            raise ConfluenceError("space key is required to look up page by title in v1 API")

        path = "/content"
        query: dict[str, str] = {
            "title": title,
            "spaceKey": space_key,
            "type": "page",
            "expand": "version,space,ancestors",
        }

        data = self._get_raw(path, query=query)
        results = data.get("results", [])
        if len(results) != 1:
            raise ConfluenceError(f"unique page not found with title: {title}")

        return self._parse_v1_page_properties(results[0])

    def get_page(self, page_id: str, *, retries: int = 3, retry_delay: float = 1.0) -> ConfluencePage:
        """
        Retrieves Confluence wiki page details and content.
        """

        path = f"/content/{page_id}"
        query = {"expand": "body.storage,version,space,ancestors"}
        last_error: requests.HTTPError | None = None

        for attempt in range(retries + 1):
            try:
                data = self._get_raw(path, query=query)
                return self._parse_v1_page(data)
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code == 404 and attempt < retries:
                    delay = retry_delay * (2**attempt) + random.uniform(0, 1)
                    LOGGER.debug(
                        "Page %s not found, retrying in %.1f seconds (attempt %d/%d)",
                        page_id,
                        delay,
                        attempt + 1,
                        retries,
                    )
                    time.sleep(delay)
                    last_error = e
                else:
                    raise

        if last_error is not None:
            raise last_error
        raise ConfluenceError(f"failed to get page: {page_id}")

    def get_page_properties(self, page_id: str) -> ConfluencePageProperties:
        """
        Retrieves Confluence wiki page details.
        """

        path = f"/content/{page_id}"
        query = {"expand": "version,space,ancestors"}
        data = self._get_raw(path, query=query)
        return self._parse_v1_page_properties(data)

    def get_page_version(self, page_id: str) -> int:
        """
        Retrieves a Confluence wiki page version.
        """

        return self.get_page_properties(page_id).version.number

    def update_page(self, page_id: str, content: str, *, title: str, version: int, message: str) -> None:
        """
        Updates a page via the Confluence API.
        """

        path = f"/content/{page_id}"

        # v1 API requires a specific structure for updates
        request = {
            "id": page_id,
            "type": "page",
            "title": title,
            "body": {
                "storage": {
                    "value": content,
                    "representation": "storage",
                }
            },
            "version": {
                "number": version,
                "minorEdit": True,
                "message": message,
            },
        }

        LOGGER.info("Updating page: %s", page_id)
        self._put(path, request, None)

    def create_page(self, *, title: str, content: str, parent_id: str, space_id: str) -> ConfluencePage:
        """
        Creates a new page via Confluence API.
        """

        LOGGER.info("Creating page: %s", title)

        # Get space key from space ID
        space_key = self.space_id_to_key(space_id)

        path = "/content"
        request = {
            "type": "page",
            "title": title,
            "space": {"key": space_key},
            "ancestors": [{"id": parent_id}],
            "body": {
                "storage": {
                    "value": content,
                    "representation": "storage",
                }
            },
        }

        url = self._build_url(path)
        response = self.session.post(
            url,
            data=object_to_json_payload(request),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            verify=True,
        )
        response.raise_for_status()
        data = response.json()

        # Re-fetch to get full page data with all expansions
        return self.get_page(str(data["id"]))

    def delete_page(self, page_id: str, *, purge: bool = False) -> None:
        """
        Deletes a page via Confluence API.

        Note: v1 API does not support purge in the same way as v2.
        The page will be moved to trash.
        """

        path = f"/content/{page_id}"
        url = self._build_url(path)

        LOGGER.info("Deleting page: %s", page_id)
        response = self.session.delete(url, verify=True)
        response.raise_for_status()

        if purge:
            LOGGER.warning("Purge is not fully supported in v1 API; page moved to trash only")

    def page_exists(self, title: str, *, space_id: str | None = None) -> str | None:
        """
        Checks if a Confluence page exists with the given title.
        """

        # Get space key
        space_key: str | None = None
        if space_id is not None:
            space_key = self.space_id_to_key(space_id)
        else:
            space_key = self.site.space_key

        if not space_key:
            raise ConfluenceError("space key is required to check page existence in v1 API")

        path = "/content"
        query = {
            "title": title,
            "spaceKey": space_key,
            "type": "page",
        }

        LOGGER.info("Checking if page exists with title: %s", title)

        data = self._get_raw(path, query=query)
        results = data.get("results", [])

        if len(results) == 1:
            return str(results[0]["id"])
        else:
            return None

    def get_or_create_page(self, title: str, parent_id: str) -> ConfluencePage:
        """
        Finds a page with the given title, or creates a new page if no such page exists.
        """

        parent_page = self.get_page_properties(parent_id)
        space_id = parent_page.spaceId
        page_id = self.page_exists(title, space_id=space_id)

        if page_id is not None:
            LOGGER.debug("Retrieving existing page: %s", page_id)
            return self.get_page(page_id)
        else:
            LOGGER.debug("Creating new page with title: %s", title)
            return self.create_page(title=title, content="", parent_id=parent_id, space_id=space_id)

    def get_labels(self, page_id: str) -> list[ConfluenceIdentifiedLabel]:
        """
        Retrieves labels for a Confluence page.
        """

        path = f"/content/{page_id}/label"
        items = self._fetch_paginated(path)

        labels: list[ConfluenceIdentifiedLabel] = []
        for item in items:
            item_dict = typing.cast(dict[str, Any], item)
            labels.append(
                ConfluenceIdentifiedLabel(
                    id=str(item_dict.get("id", "")),
                    name=item_dict.get("name", ""),
                    prefix=item_dict.get("prefix", "global"),
                )
            )
        return labels

    def add_labels(self, page_id: str, labels: list[ConfluenceLabel]) -> None:
        """
        Adds labels to a Confluence page.
        """

        path = f"/content/{page_id}/label"
        self._post(path, labels, None)

    def remove_labels(self, page_id: str, labels: list[ConfluenceLabel]) -> None:
        """
        Removes labels from a Confluence page.
        """

        path = f"/content/{page_id}/label"
        for label in labels:
            query = {"name": label.name}

            url = self._build_url(path, query)
            response = self.session.delete(url, verify=True)
            if response.text:
                LOGGER.debug("Received HTTP payload:\n%s", response.text)
            response.raise_for_status()

    def update_labels(self, page_id: str, labels: list[ConfluenceLabel], *, keep_existing: bool = False) -> None:
        """
        Assigns the specified labels to a Confluence page.
        """

        new_labels = set(labels)
        old_labels = set(ConfluenceLabel(name=label.name, prefix=label.prefix) for label in self.get_labels(page_id))

        add_labels = list(new_labels - old_labels)
        remove_labels = list(old_labels - new_labels)

        if add_labels:
            add_labels.sort()
            self.add_labels(page_id, add_labels)
        if not keep_existing and remove_labels:
            remove_labels.sort()
            self.remove_labels(page_id, remove_labels)

    def get_content_property_for_page(self, page_id: str, key: str) -> ConfluenceIdentifiedContentProperty | None:
        """
        Retrieves a content property for a Confluence page.
        """

        path = f"/content/{page_id}/property/{key}"
        try:
            data = self._get_raw(path)
            return ConfluenceIdentifiedContentProperty(
                id=str(data.get("id", "")),
                key=data.get("key", ""),
                value=data.get("value"),
                version=ConfluenceContentVersion(
                    number=data.get("version", {}).get("number", 1),
                ),
            )
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                return None
            raise

    def get_content_properties_for_page(self, page_id: str) -> list[ConfluenceIdentifiedContentProperty]:
        """
        Retrieves content properties for a Confluence page.
        """

        path = f"/content/{page_id}/property"
        items = self._fetch_paginated(path, query={"expand": "version"})

        properties: list[ConfluenceIdentifiedContentProperty] = []
        for item in items:
            item_dict = typing.cast(dict[str, Any], item)
            properties.append(
                ConfluenceIdentifiedContentProperty(
                    id=str(item_dict.get("id", "")),
                    key=item_dict.get("key", ""),
                    value=item_dict.get("value"),
                    version=ConfluenceContentVersion(
                        number=item_dict.get("version", {}).get("number", 1),
                    ),
                )
            )
        return properties

    def add_content_property_to_page(
        self, page_id: str, property: ConfluenceContentProperty
    ) -> ConfluenceIdentifiedContentProperty:
        """
        Adds a new content property to a Confluence page.
        """

        path = f"/content/{page_id}/property"
        request = {
            "key": property.key,
            "value": property.value,
        }

        data = self._post(path, request, dict)
        if data is None:
            raise ConfluenceError("failed to create content property")

        return ConfluenceIdentifiedContentProperty(
            id=str(data.get("id", "")),
            key=data.get("key", ""),
            value=data.get("value"),
            version=ConfluenceContentVersion(
                number=data.get("version", {}).get("number", 1),
            ),
        )

    def remove_content_property_from_page(self, page_id: str, property_id: str) -> None:
        """
        Removes a content property from a Confluence page.
        """

        # In v1, we need to delete by key, but we have the ID
        # First get all properties to find the key
        properties = self.get_content_properties_for_page(page_id)
        prop = next((p for p in properties if p.id == property_id), None)
        if prop is None:
            raise ConfluenceError(f"content property not found: {property_id}")

        path = f"/content/{page_id}/property/{prop.key}"
        url = self._build_url(path)
        response = self.session.delete(url, verify=True)
        response.raise_for_status()

    def update_content_property_for_page(
        self, page_id: str, property_id: str, version: int, property: ConfluenceContentProperty
    ) -> ConfluenceIdentifiedContentProperty:
        """
        Updates an existing content property associated with a Confluence page.
        """

        path = f"/content/{page_id}/property/{property.key}"
        request = {
            "key": property.key,
            "value": property.value,
            "version": {"number": version},
        }

        data = self._put(path, request, dict)
        if data is None:
            raise ConfluenceError("failed to update content property")

        return ConfluenceIdentifiedContentProperty(
            id=str(data.get("id", "")),
            key=data.get("key", ""),
            value=data.get("value"),
            version=ConfluenceContentVersion(
                number=data.get("version", {}).get("number", 1),
            ),
        )

    def update_content_properties_for_page(
        self, page_id: str, properties: list[ConfluenceContentProperty], *, keep_existing: bool = False
    ) -> None:
        """
        Updates content properties associated with a Confluence page.
        """

        old_mapping = {p.key: p for p in self.get_content_properties_for_page(page_id)}
        new_mapping = {p.key: p for p in properties}

        new_props = set(p.key for p in properties)
        old_props = set(old_mapping.keys())

        add_props = list(new_props - old_props)
        remove_props = list(old_props - new_props)
        update_props = list(old_props & new_props)

        if add_props:
            add_props.sort()
            for key in add_props:
                self.add_content_property_to_page(page_id, new_mapping[key])
        if not keep_existing and remove_props:
            remove_props.sort()
            for key in remove_props:
                self.remove_content_property_from_page(page_id, old_mapping[key].id)
        if update_props:
            update_props.sort()
            for key in update_props:
                old_prop = old_mapping[key]
                new_prop = new_mapping[key]
                if old_prop.value == new_prop.value:
                    continue
                self.update_content_property_for_page(page_id, old_prop.id, old_prop.version.number + 1, new_prop)
