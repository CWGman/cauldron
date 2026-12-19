"""Offline unit tests for body-box Wake-on-LAN and /health warm-up gate."""

from unittest.mock import patch

import pytest

from factory.wol import (
    build_magic_packet,
    ensure_body_box_ready,
    parse_mac,
)


def test_parse_mac_and_build_magic_packet() -> None:
    raw = parse_mac("aa:bb:cc:dd:ee:ff")
    assert raw == bytes.fromhex("aabbccddeeff")
    assert parse_mac("AA-BB-CC-DD-EE-FF") == raw

    packet = build_magic_packet("aa:bb:cc:dd:ee:ff")
    assert len(packet) == 102
    assert packet[:6] == b"\xff" * 6
    assert packet[6:] == raw * 16

    with pytest.raises(ValueError, match="Invalid MAC"):
        parse_mac("not-a-mac")


def test_ensure_body_box_ready_skips_wol_when_already_healthy() -> None:
    with (
        patch("factory.wol.is_llama_healthy", return_value=True),
        patch("factory.wol.send_magic_packet") as mock_send,
    ):
        assert ensure_body_box_ready(mac="aa:bb:cc:dd:ee:ff") is True
        mock_send.assert_not_called()


def test_ensure_body_box_ready_requires_mac_when_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BODY_BOX_MAC", raising=False)
    with (
        patch("factory.wol.is_llama_healthy", return_value=False),
        pytest.raises(RuntimeError, match="BODY_BOX_MAC"),
    ):
        ensure_body_box_ready()


def test_ensure_body_box_ready_wakes_and_polls_until_healthy() -> None:
    polls: list[int] = []
    with (
        patch("factory.wol.is_llama_healthy", side_effect=[False, False, True]),
        patch("factory.wol.send_magic_packet") as mock_send,
        patch("factory.wol.time.sleep"),
    ):
        ready = ensure_body_box_ready(
            mac="aa:bb:cc:dd:ee:ff",
            timeout_s=30.0,
            poll_interval_s=0.1,
            on_poll=polls.append,
        )

    assert ready is True
    mock_send.assert_called_once()
    assert polls == [1, 2]
