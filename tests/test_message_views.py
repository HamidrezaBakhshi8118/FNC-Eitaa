"""Preserve native message view counts through history and single-message reads."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fnceitaa import AccountClient, AccountMessage, AccountPeer, PeerKind
from fnceitaa.account_messages import parse_message
from fnceitaa.protocol import TLCodec, TLCodecError


PEER = AccountPeer(123, PeerKind.CHANNEL, access_hash=456)
TARGET = 1_796_000_000


def message(identifier=10, *, date=TARGET, views=None):
    value = {
        '_': 'message', 'id': identifier,
        'peer_id': {'_': 'peerChannel', 'channel_id': PEER.id},
        'date': date, 'message': 'Example channel post',
    }
    if views is not None:
        value.update(views=views, forwards=0)
    return value


def response(*messages, count=1):
    codec = TLCodec()
    value = {
        '_': 'messages.messagesSlice', 'count': count,
        'messages': list(messages), 'chats': [], 'users': [],
    }
    return SimpleNamespace(result=codec.decode(
        codec.encode(value, 'messages.Messages'), 'messages.Messages', namespace='API'))


def view_response(*counts):
    codec = TLCodec()
    value = {
        '_': 'messages.messageViews', 'chats': [], 'users': [],
        'views': [dict(_='messageViews', **({'views': count} if count is not None else {}))
                  for count in counts],
    }
    return SimpleNamespace(result=codec.decode(
        codec.encode(value, 'messages.MessageViews'), 'messages.MessageViews', namespace='API'))


def reader(tmp_path):
    client = AccountClient(tmp_path / 'offline.eitaa', auto_login=False)
    client.resolve_peer = AsyncMock(return_value=PEER)
    client._current_session = lambda: SimpleNamespace(user_id=77)
    client._message_owner = lambda owner: None
    return client


@pytest.mark.parametrize('views', [None, 0, 1234, 2**31 - 1])
def test_native_message_views_survive_wire_decoding(views):
    decoded = response(message(views=views)).result['messages'][0]
    parsed = parse_message(decoded, PEER, {})
    assert isinstance(parsed, AccountMessage)
    assert parsed.views == views
    assert parsed.id == 10 and parsed.date == TARGET
    assert parsed.text == 'Example channel post'


@pytest.mark.parametrize('views', [-1, True, 1.5, '1234', 2**31])
def test_invalid_view_counts_are_rejected(views):
    with pytest.raises(TLCodecError, match='view count'):
        parse_message(message(views=views), PEER, {})


def test_messages_without_view_counts_remain_compatible():
    assert AccountMessage(10, PEER, TARGET).views is None
    service = message()
    service['_'] = 'messageService'
    service.pop('message')
    assert parse_message(service, PEER, {}).views is None
    assert parse_message({'_': 'messageEmpty', 'id': 10}, PEER, {}) is None


def test_load_history_exposes_views_after_date_filtering_and_pagination(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(12, date=TARGET + 2, views=1),
                 message(11, date=TARGET + 1, views=1), count=5),
        response(message(10, views=1), message(9, date=TARGET - 1, views=1),
                 message(8, date=TARGET - 2, views=1), count=5),
        view_response(1234, 0, None), *[view_response(None) for _ in range(4)],
    ])

    result = asyncio.run(client.load_history(
        chat_id='@test', offset_date=TARGET * 1000, limit=3))

    assert [(item.id, item.views) for item in result] == [(10, 1234), (9, 0), (8, None)]
    calls = client._read_rpc.await_args_list
    assert [call.args[0] for call in calls] == [
        'messages.getHistory', 'messages.getHistory', *['messages.getMessagesViews'] * 5]
    history_calls = [call for call in calls if call.args[0] == 'messages.getHistory']
    view_calls = [call for call in calls if call.args[0] == 'messages.getMessagesViews']
    assert [call.args[1]['offset_id'] for call in history_calls] == [0, 11]
    assert [call.args[1]['id'] for call in view_calls] == [[10, 9, 8], [8], [8], [8], [8]]
    assert all(call.args[1]['increment'] is False for call in view_calls)
    assert [item.views_uncertain for item in result] == [False, False, True]


@pytest.mark.parametrize('method', ['load_history', 'history', 'get_history',
                                  'get_history_page', 'iter_history'])
def test_history_reads_replace_placeholder_with_actual_views(tmp_path, method):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[response(message(views=1)), view_response(1234)])

    async def scenario():
        if method == 'iter_history':
            return [item async for item in client.iter_history(chat_id='@test', limit=1)]
        result = await getattr(client, method)(chat_id='@test', limit=1)
        return result.messages if method == 'get_history_page' else result

    result = asyncio.run(scenario())
    assert result[0].views == 1234
    assert client._read_rpc.await_count == 2
    assert client._read_rpc.await_args.args == ('messages.getMessagesViews', {
        'peer': PEER.to_input_peer(), 'id': [10], 'increment': False})


def test_get_message_exposes_the_same_view_count(tmp_path):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[response(message(views=1)), view_response(1234)])
    result = asyncio.run(client.get_message(chat_id='@test', message_id=10))
    assert result.views == 1234
    assert [call.args[0] for call in client._read_rpc.await_args_list] == [
        'channels.getMessages', 'messages.getMessagesViews']


@pytest.mark.parametrize('peer', [AccountPeer(77, access_hash=789),
    AccountPeer(PEER.id, PeerKind.CHANNEL, access_hash=456, is_megagroup=True)])
def test_non_broadcast_history_does_not_request_post_views(tmp_path, peer):
    client = reader(tmp_path)
    client.resolve_peer = AsyncMock(return_value=peer)
    value = message()
    if peer.kind == PeerKind.USER:
        value['peer_id'] = {'_': 'peerUser', 'user_id': peer.id}
    client._read_rpc = AsyncMock(return_value=response(value))
    result = asyncio.run(client.load_history(chat_id='@test', limit=1))
    assert result[0].views is None
    client._read_rpc.assert_awaited_once()


def test_service_messages_are_excluded_from_view_request(tmp_path):
    client = reader(tmp_path)
    service = message(9)
    service['_'] = 'messageService'
    service.pop('message')
    service['action'] = {'_': 'messageActionEmpty'}
    client._read_rpc = AsyncMock(side_effect=[
        response(message(10, views=1), service, count=2), view_response(0)])
    result = asyncio.run(client.load_history(chat_id='@test', limit=2))
    assert [(item.id, item.views) for item in result] == [(10, 0), (9, None)]
    assert client._read_rpc.await_args.args[1]['id'] == [10]


def test_empty_history_does_not_request_views(tmp_path):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(return_value=response(count=0))
    assert asyncio.run(client.load_history(chat_id='@test', limit=3)) == []
    client._read_rpc.assert_awaited_once()


@pytest.mark.parametrize('result', [
    {'_': 'messages.messageViews', 'views': []},
    {'_': 'messages.messageViews', 'views': [{'_': 'messageViews', 'views': -1}]},
    {'_': 'messages.messageViews', 'views': [{'_': 'messageViews', 'views': True}]},
    {'_': 'messages.messageViews', 'views': [{'_': 'messageViews', 'views': '1234'}]},
    {'_': 'messages.messageViews', 'views': [{'_': 'unexpected', 'views': 1234}]},
    {'_': 'messages.messageViews', 'views': '1234'},
    {'_': 'unexpected', 'views': [{'_': 'messageViews', 'views': 1234}]},
])
def test_invalid_view_response_never_leaves_placeholder_counts(tmp_path, result):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[response(message(views=1)),
                                            SimpleNamespace(result=result)])
    with pytest.raises(TLCodecError):
        asyncio.run(client.load_history(chat_id='@test', limit=1))


def test_failed_view_request_does_not_return_placeholder_one(tmp_path):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[response(message(views=1)),
                                            ConnectionError('offline test failure')])
    with pytest.raises(ConnectionError):
        asyncio.run(client.load_history(chat_id='@test', limit=1))


@pytest.fixture
def delayed_view_wait(monkeypatch):
    wait = AsyncMock()
    monkeypatch.setattr('fnceitaa.account_client.asyncio.sleep', wait)
    return wait


def test_delayed_counts_refresh_only_remaining_ones(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(*(message(identifier, views=1) for identifier in (10, 9, 8, 7, 6)), count=5),
        view_response(1, 1200, 0, None, 1),
        view_response(687), view_response(None), view_response(1),
        view_response(None), view_response(686), view_response(None), view_response(None),
    ])
    result = asyncio.run(client.load_history('@test', limit=5))
    assert [(item.id, item.views) for item in result] == [
        (10, 687), (9, 1200), (8, 0), (7, None), (6, 686)]
    calls = client._read_rpc.await_args_list[1:]
    assert [call.args[1]['id'] for call in calls] == [
        [10, 9, 8, 7, 6], [10], [7], [6], [7], [6], [7], [7]]
    assert all(call.args[0] == 'messages.getMessagesViews' and
               call.args[1]['increment'] is False for call in calls)
    assert [call.args for call in delayed_view_wait.await_args_list] == [(2.0,), (4.0,), (8.0,), (16.0,)]


@pytest.mark.parametrize('method', ['load_history', 'get_history', 'get_history_page',
                                  'iter_history', 'get_message'])
def test_delayed_view_count_settles_on_all_message_reads(tmp_path, delayed_view_wait, method):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(views=1)), view_response(1), view_response(687)])

    async def scenario():
        if method == 'get_message':
            return await client.get_message('@test', 10)
        if method == 'iter_history':
            return [item async for item in client.iter_history('@test', limit=1)][0]
        result = await getattr(client, method)('@test', limit=1)
        return result.messages[0] if method == 'get_history_page' else result[0]

    result = asyncio.run(scenario())
    assert result.views == 687 and result.id == 10 and result.date == TARGET
    delayed_view_wait.assert_awaited_once_with(2.0)
    assert client._read_rpc.await_count == 3


def test_persistent_one_is_preserved_but_not_claimed_confirmed(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(views=1)), *[view_response(1) for _ in range(5)]])
    result = asyncio.run(client.load_history('@test', limit=1))
    assert result[0].views == 1
    assert result[0].views_uncertain is True
    assert client._read_rpc.await_count == 6
    assert [call.args for call in delayed_view_wait.await_args_list] == [(2.0,), (4.0,), (8.0,), (16.0,)]
    assert all(call.args[1]['increment'] is False
               for call in client._read_rpc.await_args_list[1:])


@pytest.mark.parametrize('views', [0, None])
def test_followup_can_resolve_a_placeholder_to_zero_or_unavailable(tmp_path, delayed_view_wait, views):
    client = reader(tmp_path)
    replies = [response(message(views=1)), view_response(1), view_response(views)]
    if views is None:
        replies.extend(view_response(None) for _ in range(3))
    client._read_rpc = AsyncMock(side_effect=replies)
    result = asyncio.run(client.load_history('@test', limit=1))
    assert result[0].views == (1 if views is None else views)
    assert result[0].views_uncertain is (views is None)
    expected_waits = [(2.0,), (4.0,), (8.0,), (16.0,)] if views is None else [(2.0,)]
    assert [call.args for call in delayed_view_wait.await_args_list] == expected_waits


def test_cancelled_view_refresh_stops_without_another_request(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[response(message(views=1)), view_response(1)])
    delayed_view_wait.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(client.load_history('@test', limit=1))
    assert client._read_rpc.await_count == 2


def test_failed_followup_does_not_silently_return_stale_one(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(views=1)), view_response(1), ConnectionError('offline test failure')])
    with pytest.raises(ConnectionError):
        asyncio.run(client.load_history('@test', limit=1))


def test_invalid_followup_is_validated_like_the_initial_response(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(views=1)), view_response(1), view_response()])
    with pytest.raises(TLCodecError):
        asyncio.run(client.load_history('@test', limit=1))


@pytest.mark.parametrize('views', [0, 687])
def test_initially_unavailable_views_are_retried_and_can_resolve(tmp_path, delayed_view_wait, views):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(views=1)), view_response(None), view_response(views)])
    result = asyncio.run(client.load_history('@test', limit=1))
    assert result[0].views == views
    assert client._read_rpc.await_count == 3
    delayed_view_wait.assert_awaited_once_with(2.0)
    assert all(call.args[1]['increment'] is False
               for call in client._read_rpc.await_args_list[1:])


def test_unavailable_views_remain_none_and_uncertain_after_retry_budget(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(views=1)), *[view_response(None) for _ in range(5)]])
    result = asyncio.run(client.load_history('@test', limit=1))
    assert result[0].views is None
    assert result[0].views_uncertain is True
    assert client._read_rpc.await_count == 6
    assert [call.args for call in delayed_view_wait.await_args_list] == [(2.0,), (4.0,), (8.0,), (16.0,)]


@pytest.mark.parametrize('views', [0, 1234])
def test_stable_history_counts_do_not_request_view_refresh(tmp_path, views):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(return_value=response(message(views=views)))
    result = asyncio.run(client.load_history('@test', limit=1))
    assert result[0].views == views
    client._read_rpc.assert_awaited_once()
    assert client._read_rpc.await_args.args[0] == 'messages.getHistory'


def test_refresh_requests_only_suspect_history_counts(tmp_path):
    client = reader(tmp_path)

    async def rpc(method, params):
        if method == 'messages.getHistory':
            return response(message(10, views=1), message(9, views=1200),
                            message(8, views=0), message(7), count=4)
        assert method == 'messages.getMessagesViews'
        assert params == {'peer': PEER.to_input_peer(), 'id': [10, 7], 'increment': False}
        return view_response(687, 688)

    client._read_rpc = AsyncMock(side_effect=rpc)
    result = asyncio.run(client.load_history('@test', limit=4))
    assert [(item.id, item.views) for item in result] == [(10, 687), (9, 1200), (8, 0), (7, 688)]
    assert client._read_rpc.await_count == 2


def test_view_refresh_obeys_eitaa_thirty_post_batch_limit(tmp_path):
    client = reader(tmp_path)
    messages = [AccountMessage(identifier, PEER, TARGET, views=1)
                for identifier in range(205, 0, -1)]
    # Mirror the observed RPC defect: entries after position 29 receive a
    # placeholder even though independent reads of those posts report 687.
    async def native_views(method, params):
        assert method == 'messages.getMessagesViews'
        return view_response(*(687 if i < 30 else 1 for i in range(len(params['id']))))

    client._read_rpc = AsyncMock(side_effect=native_views)
    result = asyncio.run(client._with_message_views(PEER, messages))
    assert len(result) == 205 and all(item.views == 687 for item in result)
    calls = client._read_rpc.await_args_list
    assert [len(call.args[1]['id']) for call in calls] == [30, 30, 30, 30, 30, 30, 25]
    assert [identifier for call in calls for identifier in call.args[1]['id']] == list(range(205, 0, -1))
    assert all(call.args[1]['increment'] is False for call in calls)


def test_view_refresh_preserves_stable_objects_and_other_message_fields(tmp_path):
    client = reader(tmp_path)
    stable = AccountMessage(11, PEER, TARGET, text='stable', views=1200)
    suspect = AccountMessage(10, PEER, TARGET, text='keep', views=1,
                             random_id=99, grouped_id=7, reply_to_msg_id=5)
    client._read_rpc = AsyncMock(return_value=view_response(687))
    result = asyncio.run(client._with_message_views(PEER, [stable, suspect]))
    assert result[0] is stable
    assert result[1].views == 687 and suspect.views == 1
    assert (result[1].text, result[1].random_id, result[1].grouped_id,
            result[1].reply_to_msg_id) == ('keep', 99, 7, 5)
    assert client._read_rpc.await_args.args[1]['id'] == [10]


def test_counter_that_loads_after_old_four_second_window_is_recovered(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[response(message(views=1)),
        view_response(1), view_response(1), view_response(1), view_response(98183)])
    result = asyncio.run(client.load_history('@test', limit=1))
    assert result[0].views == 98183 and result[0].views_uncertain is False
    assert [call.args[0] for call in delayed_view_wait.await_args_list] == [2.0, 4.0, 8.0]
    assert client._read_rpc.await_count == 5


def test_date_and_limit_exclude_all_unselected_view_requests(tmp_path):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(side_effect=[
        response(message(12, date=TARGET + 2, views=1),
                 message(11, date=TARGET + 1, views=1), count=4),
        response(message(10, views=1), message(9, date=TARGET - 1, views=1), count=4),
        view_response(1234)])
    result = asyncio.run(client.load_history('@test', offset_date=TARGET, limit=1))
    assert [(m.id, m.views) for m in result] == [(10, 1234)]
    calls = client._read_rpc.await_args_list
    assert [call.args[0] for call in calls] == [
        'messages.getHistory', 'messages.getHistory', 'messages.getMessagesViews']
    assert calls[-1].args[1]['id'] == [10]


def test_configured_waits_are_copied_and_persistent_one_stays_one(tmp_path, delayed_view_wait):
    delays = [0.25, 3.5]
    client = AccountClient(tmp_path / 'configured.eitaa', auto_login=False, views_retry_delays=delays)
    delays.clear()
    client._read_rpc = AsyncMock(return_value=view_response(1))
    result = asyncio.run(client._with_message_views(PEER, [AccountMessage(10, PEER, TARGET, views=1)]))
    assert result[0].views == 1 and result[0].views_uncertain is True
    assert [call.args[0] for call in delayed_view_wait.await_args_list] == [0.25, 3.5]
    assert client._read_rpc.await_count == 3


@pytest.mark.parametrize('delays', [None, '2,4', 2, (True,), (-1,),
    (float('nan'),), (float('inf'),), (61,), ('2',)])
def test_invalid_view_wait_configuration_is_rejected_before_connection(tmp_path, delays):
    with pytest.raises(ValueError, match='views_retry_delays'):
        AccountClient(tmp_path / 'invalid.eitaa', views_retry_delays=delays)


def test_no_followup_policy_reads_once_and_exposes_uncertainty(tmp_path, delayed_view_wait):
    client = AccountClient(tmp_path / 'once.eitaa', auto_login=False, views_retry_delays=())
    client._read_rpc = AsyncMock(return_value=view_response(1))
    result = asyncio.run(client._with_message_views(PEER, [AccountMessage(10, PEER, TARGET, views=1)]))
    assert result[0].views == 1 and result[0].views_uncertain is True
    client._read_rpc.assert_awaited_once()
    delayed_view_wait.assert_not_awaited()


def test_account_change_before_view_refresh_aborts_without_stats_request(tmp_path):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(return_value=response(message(views=1)))
    checks = 0

    def owner_check(owner):
        nonlocal checks
        checks += 1
        if checks == 3:
            from fnceitaa.errors import PeerResolveError
            raise PeerResolveError('Message peer belongs to a different account connection')

    client._message_owner = owner_check
    from fnceitaa.errors import PeerResolveError
    with pytest.raises(PeerResolveError):
        asyncio.run(client.load_history('@test', limit=1))
    client._read_rpc.assert_awaited_once()


def test_counter_below_one_is_not_replaced_or_retried(tmp_path, delayed_view_wait):
    client = reader(tmp_path)
    client._read_rpc = AsyncMock(return_value=view_response(0))
    result = asyncio.run(client._with_message_views(PEER, [AccountMessage(10, PEER, TARGET, views=1)]))
    assert result[0].views == 0 and result[0].views_uncertain is False
    client._read_rpc.assert_awaited_once()
    delayed_view_wait.assert_not_awaited()
