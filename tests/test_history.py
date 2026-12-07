import asyncio
from datetime import datetime, timedelta, timezone
import inspect
from unittest.mock import AsyncMock

import pytest

from fnceitaa import AccountClient, AccountMessage, AccountPeer, HistoryPage, PeerKind
from fnceitaa.protocol import TLCodecError

TARGET = 1_796_000_000
PEER = AccountPeer(id=77, kind=PeerKind.USER)


def message(mid, stamp=TARGET):
    return AccountMessage(mid, PEER, stamp, text='test')


def reader(*pages):
    client = AccountClient('offline-history.eitaa', auto_login=False)
    client.resolve_peer = AsyncMock(return_value=PEER)
    client._current_session = lambda: type('Session', (), {'user_id': 7})()
    client._message_owner = lambda owner: None
    client._history_page = AsyncMock(side_effect=pages)
    return client


def page(messages, next_offset=None):
    return HistoryPage(PEER, tuple(messages), None, next_offset)


def test_only_chat_id_is_required_and_default_limit_is_100():
    params = inspect.signature(AccountClient.load_history).parameters
    assert [name for name, value in params.items() if value.default is inspect.Parameter.empty] == ['self', 'chat_id']
    assert params['limit'].default == 100 and params['offset_date'].default is None


def test_latest_without_date_uses_pagination_until_limit():
    client = reader(page([message(10), message(9)], 9), page([message(8), message(7)], 7))
    result = asyncio.run(client.load_history('@test', limit=3))
    assert [m.id for m in result] == [10, 9, 8]
    assert client._history_page.await_args_list[1].kwargs['offset_id'] == 9


@pytest.mark.parametrize('offset', [TARGET, TARGET * 1000, TARGET + 0.5,
    datetime.fromtimestamp(TARGET, timezone.utc),
    datetime.fromtimestamp(TARGET, timezone(timedelta(hours=3, minutes=30))),
    datetime.fromtimestamp(TARGET, timezone.utc).replace(tzinfo=None)])
def test_date_filters_local_messages_across_pages_without_limiting_scan(offset):
    client = reader(page([message(12, TARGET + 5), message(11, TARGET + 1)], 11),
                    page([message(10), message(9, TARGET - 1)], 9),
                    page([message(8, TARGET - 2)]))
    result = asyncio.run(client.load_history('@test', offset_date=offset, limit=3))
    assert [m.id for m in result] == [10, 9, 8]
    assert all(isinstance(m, AccountMessage) for m in result)
    assert client._history_page.await_count == 3


def test_date_zero_is_not_ignored_and_short_history_returns_available_only():
    client = reader(page([message(10)]))
    assert asyncio.run(client.load_history('@test', offset_date=0, limit=3)) == []
    client = reader(page([message(10)]))
    assert len(asyncio.run(client.history('@test', limit=3))) == 1


def test_initial_cursor_and_page_size_are_forwarded():
    client = reader(page([message(10)]))
    result = asyncio.run(client.load_history('@test', offset_id=12, page_size=5, limit=1))
    assert result[0].id == 10
    assert client._history_page.await_args.kwargs == {
        'limit': 5, 'offset_id': 12, 'refresh_views': False}


@pytest.mark.parametrize('kwargs', [
    {'limit': -1}, {'limit': True}, {'limit': 1.5}, {'page_size': 0}, {'page_size': 101},
    {'offset_id': -1}, {'offset_id': True}, {'offset_date': True}, {'offset_date': 'yesterday'},
    {'offset_date': -1}, {'offset_date': float('nan')}, {'offset_date': float('inf')},
])
def test_invalid_arguments_fail_before_network_io(kwargs):
    client = reader()
    with pytest.raises(ValueError):
        asyncio.run(client.load_history('@test', **kwargs))
    client._history_page.assert_not_awaited()


def test_zero_limit_does_not_resolve_or_read():
    client = reader()
    assert asyncio.run(client.load_history('@test', limit=0)) == []
    client.resolve_peer.assert_not_awaited()


def test_missing_date_and_stalled_pagination_fail_clearly():
    client = reader(page([message(10, None)]))
    with pytest.raises(TLCodecError, match='no date'):
        asyncio.run(client.load_history('@test', offset_date=TARGET))
    client = reader(page([message(10, TARGET + 1)], 10), page([message(10, TARGET + 1)], 10))
    with pytest.raises(TLCodecError, match='did not advance'):
        asyncio.run(client.load_history('@test', offset_date=TARGET))
