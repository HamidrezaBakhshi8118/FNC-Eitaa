import asyncio
import ast
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from fnceitaa import AccountClient, Client
from fnceitaa.account import AccountHTTPTransport
from fnceitaa.errors import AccountTransportError
from fnceitaa.transport import EitaaBackend

ROOT = Path(__file__).resolve().parents[1]


def mock_account_http(monkeypatch, handler):
    original = httpx.AsyncClient
    clients = []

    def factory(**kwargs):
        client = original(transport=httpx.MockTransport(handler), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr('fnceitaa.account.httpx.AsyncClient', factory)
    return clients


def test_runtime_and_default_dependencies_no_longer_import_requests_or_bs4():
    for path in (ROOT / 'fnceitaa').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text('utf-8'))):
            names = [name.name for name in node.names] if isinstance(node, ast.Import) else \
                [node.module] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
            assert not any(name and name.split('.')[0] in ('requests', 'bs4') for name in names), path
    project = (ROOT / 'pyproject.toml').read_text('utf-8')
    assert '"requests' not in project and '"beautifulsoup4' not in project


def test_account_post_is_async_and_preserves_wire_and_closes_http(monkeypatch):
    calls = []

    async def handler(request):
        calls.append(request)
        await asyncio.sleep(0)
        assert request.content == b'wire-body'
        assert request.headers['Content-Type'] == 'application/octet-stream'
        assert request.method == 'POST'
        return httpx.Response(200, content=b'response')

    clients = mock_account_http(monkeypatch, handler)
    transport = AccountHTTPTransport(device_id='test')
    assert asyncio.run(transport._post(b'wire-body')) == b'response'
    assert len(calls) == 1 and all(client.is_closed for client in clients)


@pytest.mark.parametrize('status,body,headers', [
    (302, b'redirect', {'Location': 'https://other.invalid/'}),
    (500, b'error', {}), (200, b'', {}),
    (200, b'data', {'Content-Length': 'wrong'}),
    (200, b'data', {'Content-Length': '-1'}),
    (200, b'data', {'Content-Length': str(2**40)}),
])
def test_bad_account_responses_fail_without_following_or_retrying(monkeypatch, status, body, headers):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(status, content=body, headers=headers)

    clients = mock_account_http(monkeypatch, handler)
    with pytest.raises(AccountTransportError):
        asyncio.run(AccountHTTPTransport(device_id='test')._post(b'data'))
    assert len(calls) == 1 and all(client.is_closed for client in clients)


def test_account_stream_size_limit_is_enforced_without_content_length(monkeypatch):
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'x' * (64 * 1024)

    async def handler(request):
        return httpx.Response(200, stream=Chunks())

    clients = mock_account_http(monkeypatch, handler)
    transport = AccountHTTPTransport(device_id='test')
    transport.codec.limits = SimpleNamespace(max_payload_bytes=16)
    with pytest.raises(AccountTransportError, match='size limit'):
        asyncio.run(transport._post(b'body'))
    assert all(client.is_closed for client in clients)


def test_deadline_is_bounded_and_event_loop_keeps_running(monkeypatch):
    async def scenario():
        beats = []

        async def handler(request):
            await asyncio.sleep(5)
            return httpx.Response(200, content=b'data')

        clients = mock_account_http(monkeypatch, handler)
        transport = AccountHTTPTransport(device_id='test', deadline=0.04)

        async def heartbeat():
            for _ in range(3):
                await asyncio.sleep(0.005)
                beats.append(1)

        ticker = asyncio.create_task(heartbeat())
        with pytest.raises(AccountTransportError):
            await transport._post(b'data')
        await ticker
        assert len(beats) == 3 and all(client.is_closed for client in clients)

    asyncio.run(scenario())


def test_rpc_cancellation_does_not_release_inflight_slot(monkeypatch):
    async def scenario():
        transport = AccountHTTPTransport(device_id='test')
        entered, finish = asyncio.Event(), asyncio.Event()
        calls = []

        async def post(payload):
            calls.append(payload)
            entered.set()
            await finish.wait()
            return transport.codec.encode(True, 'Bool')

        monkeypatch.setattr(transport, '_post', post)
        first = asyncio.create_task(transport.invoke('account.updateStatus', {'offline': False}))
        await entered.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert transport._lock.locked()
        second = asyncio.create_task(transport.invoke('account.updateStatus', {'offline': False}))
        await asyncio.sleep(0)
        assert len(calls) == 1
        finish.set()
        assert (await second).result is True
        await asyncio.sleep(0)
        assert not transport._lock.locked()

    asyncio.run(scenario())


def test_full_binary_rpc_roundtrip_uses_native_async_http(monkeypatch):
    transport = AccountHTTPTransport(device_id='test')

    async def handler(request):
        assert request.content == transport.encode_request('account.updateStatus', {'offline': False})
        return httpx.Response(200, content=transport.codec.encode(True, 'Bool'))

    clients = mock_account_http(monkeypatch, handler)
    reply = asyncio.run(transport.invoke('account.updateStatus', {'offline': False}))
    assert reply.result is True and reply.request_id > 0
    assert all(client.is_closed for client in clients)


PUBLIC_HTML = '''<html><body>
<div class="etme_channel_info_header_title">Test <b>Channel</b></div>
<img class="etme_page_photo_image" src="/image.jpg">
<div class="etme_channel_info_description">About<br>channel</div>
<span class="verified-icon"></span><span class="counter_value">۱۲۳۴</span>
<div class="etme_widget_message_bubble">
  <div class="etme_widget_message_text">Hello<br>World</div>
  <a class="etme_widget_message_photo_wrap" style="background-image:url('/photo.jpg')"></a>
  <span class="etme_widget_message_views">1.2K</span>
  <div class="etme_widget_message_meta"><a href="https://eitaa.com/test/7">
    <time datetime="2026-12-01T10:00:00+00:00">10:00</time></a></div>
</div></body></html>'''


def test_public_async_parser_preserves_member_message_and_image_fields():
    async def scenario():
        calls = []

        async def handler(request):
            calls.append(request)
            await asyncio.sleep(0)
            return httpx.Response(200, text=PUBLIC_HTML)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            backend = EitaaBackend(http_client=http)
            info = await backend.get_info('test')
            assert info == {'name': 'Test Channel', 'image_url': 'https://eitaa.com/image.jpg',
                            'is_verified': True, 'is_channel': True, 'users': '۱۲۳۴',
                            'description': 'About\nchannel'}
            message = await backend.get_message('test', 7)
            assert message['message_number'] == 7 and message['text'] == 'Hello\nWorld'
            assert message['views'] == '1.2K' and message['image_link'] == 'https://eitaa.com/photo.jpg'
            assert message['iso_time'] == '2026-12-01T10:00:00+00:00'
            assert calls[-1].url.params['before'] == '8'
            await backend.aclose()
            assert not http.is_closed  # Injected client remains caller-owned.

    asyncio.run(scenario())


def test_public_client_reuses_and_closes_its_async_connection(monkeypatch):
    async def scenario():
        async def handler(request):
            return httpx.Response(200, text=PUBLIC_HTML)

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        backend = EitaaBackend(http_client=http)
        backend._owns_client = True
        monkeypatch.setattr('fnceitaa.client.Eitaa', lambda *args: backend)
        async with Client() as client:
            assert (await client.get_chat_info('test'))['users'] == '۱۲۳۴'
            assert (await client.get_message('test', 7)).id == 7
        assert http.is_closed

    asyncio.run(scenario())


def test_eitaayar_async_upload_payload_and_token_log_redaction(caplog, tmp_path):
    async def scenario():
        calls = []

        async def handler(request):
            calls.append(await request.aread())
            return httpx.Response(200, json={'ok': True, 'result': {'message_id': 1}})

        file = tmp_path / 'document.txt'
        file.write_text('file-data', encoding='utf-8')
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            backend = EitaaBackend('private-test-token', http_client=http)
            assert (await backend.send_message(7, 'hello'))['ok']
            assert (await backend.send_file(7, file, 'caption'))['ok']
        assert b'hello' in calls[0] and b'file-data' in calls[1] and b'caption' in calls[1]

    caplog.set_level('INFO', logger='httpx')
    asyncio.run(scenario())
    assert 'private-test-token' not in caplog.text
    assert '[redacted]' in caplog.text
