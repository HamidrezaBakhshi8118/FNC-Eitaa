"""Async HTTP for Eitaayar/public pages; account RPCs do not parse HTML."""
import logging
import re
from urllib.parse import urljoin

import httpx
from lxml import html

TIMEOUT = httpx.Timeout(30, connect=10)
PUBLIC_BASE = "https://eitaa.com/"


class _RedactEitaayarURL(logging.Filter):
    """HTTPX logs URLs at INFO; Eitaayar embeds a token in that URL."""
    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple(
                re.sub(r'(https://eitaayar\.ir/api/)[^/\s]+', r'\1[redacted]', str(value))
                if isinstance(value, (str, httpx.URL)) else value
                for value in record.args
            )
        return True


if not any(isinstance(item, _RedactEitaayarURL) for item in logging.getLogger('httpx').filters):
    logging.getLogger('httpx').addFilter(_RedactEitaayarURL())


def _nodes(root, class_name):
    return root.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), $name)]',
                      name=' ' + class_name + ' ')


def _first(nodes):
    return next(iter(nodes), None)


def _text(node, separator=''):
    return separator.join(part.strip() for part in node.itertext() if part.strip()) if node is not None else ''


class EitaaBackend:
    def __init__(self, token=None, *, http_client=None):
        self.token = token
        self._owns_client = http_client is None
        self._http = http_client if http_client is not None else httpx.AsyncClient(timeout=TIMEOUT)

    async def aclose(self):
        if self._owns_client:
            await self._http.aclose()

    async def _page(self, username, before=None):
        response = await self._http.get(urljoin(PUBLIC_BASE, username),
                                        params={"before": before} if before is not None else None,
                                        follow_redirects=True)
        response.raise_for_status()
        return html.document_fromstring(response.text or '<html></html>',
                                        parser=html.HTMLParser(no_network=True))

    @staticmethod
    def _parse_messages(soup):
        messages = []
        for bubble in _nodes(soup, 'etme_widget_message_bubble'):
            meta_container = _first(_nodes(bubble, 'etme_widget_message_meta'))
            meta = _first(meta_container.xpath('.//a[@href]')) if meta_container is not None else None
            if meta is None:
                continue
            match = re.search(r"/(\d+)(?:[?#].*)?$", meta.get('href', ''))
            if match is None:
                continue
            text = _first(_nodes(bubble, 'etme_widget_message_text'))
            photo = _first(_nodes(bubble, 'etme_widget_message_photo_wrap'))
            image = None
            if photo is not None:
                image_match = re.search(r"url\(['\"]?([^)'\"]+)['\"]?\)", photo.get('style', ''))
                if image_match:
                    image = urljoin(PUBLIC_BASE, image_match[1])
            views = _first(_nodes(bubble, 'etme_widget_message_views'))
            timestamp = _first(meta.xpath('.//time'))
            messages.append({
                "message_number": int(match[1]), "text": _text(text, '\n'), "image_link": image,
                "views": _text(views) if views is not None else None,
                "iso_time": timestamp.get('datetime') if timestamp is not None else None,
            })
        return messages

    async def get_latest_messages(self, username):
        return self._parse_messages(await self._page(username))

    async def get_message(self, username, message_id):
        for message in self._parse_messages(await self._page(username, before=message_id + 1)):
            if message["message_number"] == message_id:
                return message
        return None

    async def get_info(self, username):
        soup = await self._page(username)
        title = _first(_nodes(soup, 'etme_channel_info_header_title'))
        is_channel = title is not None
        if title is None:
            title = _first(_nodes(soup, 'etme_page_title'))
        if title is None:
            return None
        photos = _nodes(soup, 'etme_page_photo_image')
        images = [image for node in photos for image in ([node] if node.tag == 'img' else node.xpath('.//img'))]
        image = _first(images)
        description = _first(_nodes(soup, 'etme_channel_info_description'))
        if description is None:
            description = _first(_nodes(soup, 'etme_page_description'))
        users = _first(_nodes(soup, 'counter_value'))
        return {
            "name": " ".join(_text(title, ' ').split()),
            "image_url": urljoin(PUBLIC_BASE, image.get('src')) if image is not None and image.get('src') else None,
            "is_verified": bool(_nodes(soup, 'verified-icon')), "is_channel": is_channel,
            "users": _text(users) if users is not None else None,
            "description": _text(description, '\n') if description is not None else None,
        }

    async def _post(self, method, data, files=None):
        response = await self._http.post(f"https://eitaayar.ir/api/{self.token}/{method}",
                                        data=data, files=files, follow_redirects=False)
        response.raise_for_status()
        return response.json()

    async def send_message(self, chat_id, text, reply_to_message_id=None):
        return await self._post("sendMessage", {
            "chat_id": chat_id, "text": text,
            "reply_to_message_id": reply_to_message_id if reply_to_message_id is not None else "",
        })

    async def send_file(self, chat_id, file, caption="", reply_to_message_id=None):
        with open(file, 'rb') as stream:
            return await self._post("sendFile", {
                "chat_id": chat_id, "caption": caption,
                "reply_to_message_id": reply_to_message_id if reply_to_message_id is not None else "",
            }, files={"file": stream})
