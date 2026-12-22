from unittest import mock

import pytest


@pytest.mark.parametrize("fail_at", [None, "connect", "call"])
async def test_status_connection_is_websocket_only_and_always_closed(fail_at, testapp):
    from beets_flask.server.websocket import status

    client = mock.Mock(
        connect=mock.AsyncMock(),
        call=mock.AsyncMock(),
        disconnect=mock.AsyncMock(),
        shutdown=mock.AsyncMock(),
    )
    if fail_at:
        getattr(client, fail_at).side_effect = RuntimeError("Connection failed")
    with mock.patch.object(
        status.socketio, "AsyncClient", return_value=client
    ) as constructor:
        await status.send_status_update(status.FileSystemUpdate())
    constructor.assert_called_once_with(json=status.json, reconnection=False)
    assert client.connect.call_args.kwargs["transports"] == ["websocket"]
    client.disconnect.assert_awaited_once()
    client.shutdown.assert_awaited_once()
