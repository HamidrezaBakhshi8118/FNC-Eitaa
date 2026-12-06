"""Bounded recovery for transient read failures; writes and invalid replies fail once."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from fnceitaa import AccountClient
from fnceitaa.account import AccountHTTPTransport
from fnceitaa.errors import (AccountRPCError, AccountStateError, AccountTransportError,
                            SessionRevokedError)
from fnceitaa.protocol import TLCodecError


@pytest.fixture
def pause(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr('fnceitaa.account_client.asyncio.sleep', sleep)
    return sleep


def reader(tmp_path, *results):
    client = AccountClient(tmp_path / 'offline.eitaa', auto_login=False)
    client._connected = client._authorized = True
    client._transport = SimpleNamespace(invoke=AsyncMock(side_effect=results))
    return client


def mock_http(monkeypatch, handler):
    original = httpx.AsyncClient
    clients = []

    def factory(**kwargs):
        client = original(transport=httpx.MockTransport(handler), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr('fnceitaa.account.httpx.AsyncClient', factory)
    return clients


def test_real_read_timeout_is_recovered_by_the_read_rpc(tmp_path, monkeypatch, pause):
    transport = AccountHTTPTransport(device_id='offline-test')
    requests = []

    async def handler(request):
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout('PRIVATE transport details', request=request)
        return httpx.Response(200, content=transport.codec.encode([], 'Vector<User>'))

    clients = mock_http(monkeypatch, handler)
    client = reader(tmp_path)
    client._transport = transport
    result = asyncio.run(client._read_rpc('users.getUsers', {'id': [{'_': 'inputUserSelf'}]}))
    assert result.result == [] and len(requests) == 2
    assert all(item.is_closed for item in clients)
    pause.assert_awaited_once_with(0.5)


@pytest.mark.parametrize('error_type,retryable', [
    (httpx.ReadTimeout, True), (httpx.ConnectTimeout, True),
    (httpx.ConnectError, True), (httpx.ReadError, True),
    (httpx.WriteError, True), (httpx.RemoteProtocolError, True),
    (httpx.LocalProtocolError, False),
])
def test_network_failure_metadata_is_safe(error_type, retryable):
    transport = AccountHTTPTransport(device_id='offline-test')
    transport._read_response = AsyncMock(side_effect=error_type('PRIVATE transport details'))
    with pytest.raises(AccountTransportError) as caught:
        asyncio.run(transport._post(b'PRIVATE payload'))
    assert caught.value.retryable is retryable
    assert error_type.__name__ in str(caught.value)
    assert 'PRIVATE' not in str(caught.value)
    transport._read_response.assert_awaited_once()


@pytest.mark.parametrize('status,retryable', [
    (408, True), (500, True), (502, True), (503, True), (504, True),
    (302, False), (400, False), (401, False), (403, False), (404, False), (429, False),
])
def test_http_status_retry_policy_does_not_retry_in_the_transport(monkeypatch, status, retryable):
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(status, content=b'error')

    mock_http(monkeypatch, handler)
    with pytest.raises(AccountTransportError) as caught:
        asyncio.run(AccountHTTPTransport(device_id='test')._post(b'data'))
    assert caught.value.status == status and caught.value.retryable is retryable
    assert len(calls) == 1


@pytest.mark.parametrize('method,params', [
    ('contacts.resolveUsername', {'username': 'test'}),
    ('messages.getHistory', {}), ('messages.getMessages', {}),
    ('channels.getMessages', {}), ('channels.getFullChannel', {}),
    ('messages.getMessagesViews', {'increment': False}),
])
def test_transient_read_failure_recovers_without_token_renewal(tmp_path, pause, method, params):
    response = SimpleNamespace(result='ok')
    client = reader(tmp_path, AccountTransportError('timeout', retryable=True), response)
    client._refresh_token = AsyncMock()
    assert asyncio.run(client._read_rpc(method, params)) is response
    assert client._transport.invoke.await_count == 2
    client._refresh_token.assert_not_awaited()
    pause.assert_awaited_once_with(0.5)


@pytest.mark.parametrize('method,params', [
    ('messages.sendMessage', {}), ('messages.sendMedia', {}),
    ('messages.deleteMessages', {}), ('messages.readHistory', {}),
    ('auth.sendCode', {}), ('eitaaRefreshToken', {}),
    ('messages.getMessagesViews', {'increment': True}),
    ('messages.getMessagesViews', {'increment': 0}),
    ('messages.getMessagesViews', {}),
])
def test_mutations_and_non_readonly_view_requests_are_never_retried(tmp_path, pause, method, params):
    error = AccountTransportError('timeout', retryable=True)
    client = reader(tmp_path, error)
    with pytest.raises(AccountTransportError) as caught:
        asyncio.run(client._read_rpc(method, params))
    assert caught.value is error
    client._transport.invoke.assert_awaited_once()
    pause.assert_not_awaited()


def test_retries_stop_after_three_attempts(tmp_path, pause):
    error = AccountTransportError('timeout', retryable=True)
    client = reader(tmp_path, error, error, error)
    with pytest.raises(AccountTransportError) as caught:
        asyncio.run(client._read_rpc('contacts.resolveUsername', {'username': 'test'}))
    assert caught.value is error
    assert client._transport.invoke.await_count == 3
    assert [call.args for call in pause.await_args_list] == [(0.5,), (1.0,)]


@pytest.mark.parametrize('error', [AccountTransportError('invalid response'),
    AccountRPCError(420, 'FLOOD_WAIT_30'), TLCodecError('invalid response')])
def test_non_transient_failures_are_not_retried(tmp_path, pause, error):
    client = reader(tmp_path, error)
    with pytest.raises(type(error)):
        asyncio.run(client._read_rpc('messages.getHistory', {}))
    client._transport.invoke.assert_awaited_once()
    pause.assert_not_awaited()


def test_token_expiry_still_renews_only_once(tmp_path, pause):
    client = reader(tmp_path, AccountStateError('eitaa_updates_expire_token'),
                    AccountStateError('eitaa_updates_expire_token'))
    client._refresh_token = AsyncMock()
    with pytest.raises(AccountStateError):
        asyncio.run(client._read_rpc('messages.getHistory', {}))
    client._refresh_token.assert_awaited_once()
    assert client._transport.invoke.await_count == 2 and not client._authorized
    pause.assert_not_awaited()


def test_revoked_session_is_still_reported_without_retry(tmp_path, pause):
    client = reader(tmp_path, AccountRPCError(401, 'SESSION_REVOKED'))
    with pytest.raises(SessionRevokedError):
        asyncio.run(client._read_rpc('contacts.resolveUsername', {'username': 'test'}))
    client._transport.invoke.assert_awaited_once()
    assert not client._authorized
    pause.assert_not_awaited()


def test_cancellation_stops_without_retry(tmp_path, pause):
    client = reader(tmp_path, asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(client._read_rpc('messages.getHistory', {}))
    client._transport.invoke.assert_awaited_once()
    pause.assert_not_awaited()


def test_cancellation_during_backoff_stops_without_retry(tmp_path, pause):
    client = reader(tmp_path, AccountTransportError('timeout', retryable=True))
    pause.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(client._read_rpc('messages.getHistory', {}))
    client._transport.invoke.assert_awaited_once()


def test_session_identity_read_also_recovers(tmp_path, pause):
    value = {'_': 'user', 'id': 77}
    client = reader(tmp_path, AccountTransportError('timeout', retryable=True),
                    SimpleNamespace(result=[value]))
    client._session = SimpleNamespace(user_id=77)
    client._cache_entities = Mock()
    assert asyncio.run(client._get_me()) == value
    assert client._transport.invoke.await_count == 2
