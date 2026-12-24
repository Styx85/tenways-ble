from datetime import datetime

import pytest

from tenways_ble import protocol
from tenways_ble.profiles import AGO, LONGTAIL_DUO
from tenways_ble.protocol import (
    FrameAssembler,
    TenwaysProtocolError,
    build_frame,
    crc16_modbus,
    decode_device_info,
    decode_status,
    parse_frame,
    parse_tlv,
)

from .frames import CLEAR_TRIP_WRITE, CLOCK_REPLY, CLOCK_WRITE, INFO_REPLY, INFO_REQUEST, STATUS_REPLY, STATUS_REQUEST


def reframe(frame_type: int, count: int, payload: bytes) -> bytes:
    # Callers keep the request's count even when they drop entries: the bike has
    # always answered with every key asked for, so only the payload is varied here.
    """Build a frame with a correct CRC around a modified payload."""
    return build_frame(frame_type, count, payload)


def test_status_request_matches_capture():
    assert protocol.STATUS_REQUEST == STATUS_REQUEST


def test_info_request_matches_capture():
    assert protocol.INFO_REQUEST == INFO_REQUEST


def test_request_crc():
    assert crc16_modbus(STATUS_REQUEST[:-3]) == 0x8491


def test_reply_crc():
    assert crc16_modbus(STATUS_REPLY[:-3]) == 0x83D3


@pytest.mark.parametrize("frame", [STATUS_REQUEST, STATUS_REPLY, INFO_REQUEST, INFO_REPLY, CLOCK_WRITE, CLOCK_REPLY])
def test_all_recorded_frames_validate(frame):
    parse_frame(frame)


def test_status_reply_decodes():
    status = decode_status(STATUS_REPLY)
    assert status.battery_percent == 68
    assert status.odometer_km == 120.1
    assert status.trip_km == 120.1
    assert status.max_speed_kmh == 44.7
    assert status.average_speed_kmh == 12.6
    assert status.ride_time_s == 34116
    assert status.speed_kmh == 0.0
    assert (status.raw_0b, status.raw_11, status.raw_23, status.raw_4f) == (655, 0, 0, 1)


def _status_with(old: str, new: str):
    payload = parse_frame(STATUS_REPLY).payload.replace(bytes.fromhex(old), bytes.fromhex(new))
    return decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))


def test_odometer_is_field_0c_and_trip_is_field_09():
    # The app shows 0x0C as odometer and stores 0x09 as trip distance. The
    # capture has both at 1201, so build a reply where they differ.
    status = _status_with("09 04 00 00 04 b1", "09 04 00 00 00 64")
    assert status.trip_km == 10.0
    assert status.odometer_km == 120.1


def test_decoded_properties_for_parked_bike():
    status = decode_status(STATUS_REPLY)
    assert status.light_on is False
    # 655 = 0x028F: the app treats it as 0, so there is no range.
    assert status.remaining_range_km is None
    assert status.power_w == 0


@pytest.mark.parametrize(("hexvalue", "expected"), [("00 3c", 60), ("00 2b", 43), ("00 80", None), ("ff ff", None)])
def test_remaining_range(hexvalue, expected):
    assert _status_with("0b 02 02 8f", f"0b 02 {hexvalue}").remaining_range_km == expected


def test_light_and_power_values():
    status = _status_with("11 01 00", "11 01 01")
    assert status.light_on is True
    assert _status_with("23 02 00 00", "23 02 00 fa").power_w == 250
    assert _status_with("23 02 00 00", "23 02 ff ff").power_w is None


def test_decoded_properties_without_optional_fields():
    payload = parse_frame(STATUS_REPLY).payload
    for chunk in ("0b 02 02 8f", "11 01 00", "23 02 00 00"):
        payload = payload.replace(bytes.fromhex(chunk), b"")
    status = decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))
    assert (status.light_on, status.remaining_range_km, status.power_w) == (None, None, None)


def test_info_reply_decodes():
    info = decode_device_info(INFO_REPLY)
    assert info.firmware == "2.20.16"
    assert info.serial == "YJ250319A002340"


def test_corrupted_byte_fails_crc():
    bad = bytearray(STATUS_REPLY)
    bad[12] ^= 1
    with pytest.raises(TenwaysProtocolError, match="CRC"):
        decode_status(bytes(bad))


def test_truncated_frame_rejected():
    with pytest.raises(TenwaysProtocolError):
        decode_status(STATUS_REPLY[:-4] + b"\x45")


def test_wrong_type_rejected():
    bad = bytearray(STATUS_REPLY)
    bad[0] = 0x30
    with pytest.raises(TenwaysProtocolError, match="type"):
        parse_frame(bytes(bad))


def test_write_type_not_accepted_as_status():
    frame = reframe(protocol.TYPE_WRITE, len(protocol.STATUS_KEYS), parse_frame(STATUS_REPLY).payload)
    with pytest.raises(TenwaysProtocolError, match="type"):
        decode_status(frame)


def test_wrong_header_byte_rejected():
    bad = bytearray(STATUS_REPLY)
    bad[1] = 0x01
    with pytest.raises(TenwaysProtocolError, match="header"):
        parse_frame(bytes(bad))


def test_wrong_length_rejected():
    bad = bytearray(STATUS_REPLY)
    bad[2] -= 1
    with pytest.raises(TenwaysProtocolError, match="length"):
        parse_frame(bytes(bad))


def test_missing_end_byte_rejected():
    with pytest.raises(TenwaysProtocolError, match="end"):
        parse_frame(STATUS_REPLY[:-1] + b"\x00")


def test_duplicate_tlv_rejected():
    payload = parse_frame(STATUS_REPLY).payload + bytes.fromhex("0f 01 44")
    with pytest.raises(TenwaysProtocolError, match="duplicate"):
        decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))


def test_truncated_tlv_rejected():
    payload = parse_frame(STATUS_REPLY).payload + bytes.fromhex("23 04 00")
    with pytest.raises(TenwaysProtocolError, match="truncated"):
        decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))


def test_wrong_key_count_rejected():
    with pytest.raises(TenwaysProtocolError, match="key count"):
        decode_status(INFO_REPLY)


def test_missing_required_field_rejected():
    payload = parse_frame(STATUS_REPLY).payload.replace(bytes.fromhex("0f 01 44"), b"")
    with pytest.raises(TenwaysProtocolError, match="0x0f"):
        decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))


def test_malformed_required_field_rejected():
    payload = parse_frame(STATUS_REPLY).payload.replace(bytes.fromhex("0f 01 44"), bytes.fromhex("0f 02 00 44"))
    with pytest.raises(TenwaysProtocolError, match="0x0f"):
        decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))


@pytest.mark.parametrize("profile", [LONGTAIL_DUO, AGO], ids=lambda p: p.name)
@pytest.mark.parametrize("entry", ["0c 04 00 00 04 b1", "09 04 00 00 04 b1", "0a 04 00 00 85 44", "0f 01 44"])
def test_entry_without_a_value_is_rejected_not_read_as_zero(profile, entry):
    # An entry the bike answers with no value (size 0) must not become 0: an odometer
    # going from 120.1 km to 0 would start a bogus trip downstream.
    empty = bytes.fromhex(entry)[:1] + b"\x00"
    payload = parse_frame(STATUS_REPLY).payload.replace(bytes.fromhex(entry), empty)
    assert payload != parse_frame(STATUS_REPLY).payload  # the entry was there
    with pytest.raises(TenwaysProtocolError, match="missing or malformed"):
        decode_status(reframe(protocol.TYPE_READ, len(profile.status_keys), payload), profile)


def test_optional_entry_without_a_value_becomes_none():
    payload = parse_frame(STATUS_REPLY).payload.replace(bytes.fromhex("23 02 00 00"), bytes.fromhex("23 00"))
    status = decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))
    assert status.raw_23 is None and status.power_w is None


def test_battery_out_of_range_rejected():
    payload = parse_frame(STATUS_REPLY).payload.replace(bytes.fromhex("0f 01 44"), bytes.fromhex("0f 01 65"))
    with pytest.raises(TenwaysProtocolError, match="battery"):
        decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))


def test_missing_optional_fields_keep_required_values():
    payload = parse_frame(STATUS_REPLY).payload
    for chunk in ("06 02 00 00", "0b 02 02 8f", "11 01 00", "23 02 00 00", "4f 01 01"):
        payload = payload.replace(bytes.fromhex(chunk), b"")
    status = decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))
    assert status.battery_percent == 68
    assert status.odometer_km == 120.1
    assert status.speed_kmh is None
    assert status.raw_0b is None


def test_malformed_optional_field_becomes_none():
    payload = parse_frame(STATUS_REPLY).payload.replace(bytes.fromhex("0b 02 02 8f"), bytes.fromhex("0b 01 02"))
    status = decode_status(reframe(protocol.TYPE_READ, len(protocol.STATUS_KEYS), payload))
    assert status.raw_0b is None
    assert status.battery_percent == 68


def test_assembler_single_frame():
    assert FrameAssembler().feed(STATUS_REPLY) == [STATUS_REPLY]


@pytest.mark.parametrize("size", [1, 7, 20])
def test_assembler_fragmented_frame(size):
    assembler = FrameAssembler()
    out = []
    for i in range(0, len(STATUS_REPLY), size):
        out += assembler.feed(STATUS_REPLY[i:i + size])
    assert out == [STATUS_REPLY]


def test_assembler_multiple_frames_in_one_chunk():
    assert FrameAssembler().feed(INFO_REPLY + STATUS_REPLY + CLOCK_REPLY) == [INFO_REPLY, STATUS_REPLY, CLOCK_REPLY]


def test_assembler_partial_then_rest_with_next_frame():
    assembler = FrameAssembler()
    assert assembler.feed(STATUS_REPLY[:30]) == []
    assert assembler.feed(STATUS_REPLY[30:] + INFO_REPLY[:10]) == [STATUS_REPLY]
    assert assembler.feed(INFO_REPLY[10:]) == [INFO_REPLY]


def test_assembler_resyncs_after_garbage():
    assembler = FrameAssembler()
    assert assembler.feed(b"\x00\xff\x45" + STATUS_REPLY[20:40] + STATUS_REPLY) == [STATUS_REPLY]


def test_assembler_recovers_from_bad_length_byte():
    bad = bytearray(STATUS_REPLY)
    bad[2] = 0x05
    assert FrameAssembler().feed(bytes(bad) + INFO_REPLY) == [INFO_REPLY]


def test_assembler_buffer_is_bounded():
    assembler = FrameAssembler(max_buffer=64)
    assembler.feed(b"\x62\x00\xff" + b"\x00" * 100)
    assert assembler.feed(STATUS_REPLY) == [STATUS_REPLY]


def test_build_frame_refuses_unknown_type():
    with pytest.raises(ValueError):
        build_frame(0x30, len(protocol.STATUS_KEYS))


def test_assembler_bogus_length_does_not_hide_valid_reply():
    assembler = FrameAssembler()
    frames = assembler.feed(bytes.fromhex("62 00 ff") + STATUS_REPLY)
    assert frames == [STATUS_REPLY]


def test_assembler_false_candidate_does_not_swallow_valid_reply():
    # A bogus header whose length byte makes the candidate end on the reply's final 0x45.
    length = len(STATUS_REPLY) + 3 - 6
    data = bytes([0x62, 0x00, length]) + STATUS_REPLY
    assert data[-1] == 0x45
    assembler = FrameAssembler()
    assert assembler.feed(data) == [STATUS_REPLY]
    assert decode_status(STATUS_REPLY).battery_percent == 68


def test_assembler_still_returns_corrupt_frames_for_logging():
    bad = bytearray(STATUS_REPLY)
    bad[12] ^= 1
    assembler = FrameAssembler()
    assert assembler.feed(bytes(bad)) == [bytes(bad)]


def test_clock_write_matches_capture():
    from datetime import datetime

    assert protocol.build_clock_write(datetime(2026, 10, 18, 14, 32, 18)) == CLOCK_WRITE


def test_clock_write_uses_wall_clock_fields_only():
    from datetime import datetime, timezone

    naive = protocol.build_clock_write(datetime(2026, 11, 13, 9, 5, 7))
    aware = protocol.build_clock_write(datetime(2026, 11, 13, 9, 5, 7, tzinfo=timezone.utc))
    assert naive == aware
    assert parse_frame(naive).type == protocol.TYPE_WRITE


@pytest.mark.parametrize("year", [1999, 2256])
def test_clock_write_rejects_years_it_cannot_encode(year):
    from datetime import datetime

    with pytest.raises(ValueError):
        protocol.build_clock_write(datetime(year, 1, 1))


def test_count_byte_is_number_of_keys():
    # Byte 3 counts keys (requests) or TLV entries (replies, writes); it is no command code.
    assert protocol.STATUS_REQUEST[3] == len(protocol.STATUS_KEYS) == 0x0B
    assert protocol.INFO_REQUEST[3] == len(protocol.INFO_KEYS) == 0x04
    assert parse_frame(STATUS_REPLY).count == len(parse_tlv(parse_frame(STATUS_REPLY).payload))
    assert parse_frame(INFO_REPLY).count == len(parse_tlv(parse_frame(INFO_REPLY).payload))
    assert protocol.build_clock_write(datetime(2026, 11, 14, 14, 4, 37))[3] == protocol.WRITE_COUNT == 1
    # CLOCK_REPLY is left out: its one TLV says size 7 but carries 6 bytes.
    assert parse_frame(CLOCK_REPLY).count == 1


def test_deprecated_command_names_still_work():
    assert (protocol.CMD_STATUS, protocol.CMD_INFO, protocol.CMD_CLOCK) == (0x0B, 0x04, 0x01)
    assert parse_frame(STATUS_REPLY).cmd == 0x0B


def test_legacy_build_read_request_form():
    assert protocol.build_read_request(0x0B, protocol.STATUS_KEYS) == protocol.STATUS_REQUEST
    with pytest.raises(ValueError):
        protocol.build_read_request(0x0A, protocol.STATUS_KEYS)


def test_clear_trip_write_is_the_app_frame():
    assert protocol.CLEAR_TRIP_WRITE == CLEAR_TRIP_WRITE
    frame = parse_frame(CLEAR_TRIP_WRITE)
    assert (frame.type, frame.count, parse_tlv(frame.payload)) == (protocol.TYPE_WRITE, 1, {0x2D: b"\x01"})
