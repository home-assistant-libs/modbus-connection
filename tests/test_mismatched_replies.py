"""Both backends reject a well-formed reply that does not match the request."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import ModuleType
from typing import Any

import pytest

from modbus_connection import (
    ModbusProtocolError,
    ModbusTcpParams,
    ModbusTimeoutError,
    ModbusUnit,
    pymodbus,
    tmodbus,
)

type Call = Callable[[ModbusUnit], Awaitable[Any]]


@pytest.fixture(params=[pymodbus, tmodbus], ids=["pymodbus", "tmodbus"])
def backend(request: pytest.FixtureRequest) -> ModuleType:
    return request.param


@asynccontextmanager
async def _unit_answering(
    backend: ModuleType, reply: str, timeout: float | None = None
) -> AsyncIterator[tuple[ModbusUnit, list[bytes]]]:
    """Yield a unit whose device answers each request with the PDU ``reply``."""
    pdu = bytes.fromhex(reply)
    requests: list[bytes] = []

    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                header = await reader.readexactly(7)
                length = int.from_bytes(header[4:6], "big")
                requests.append(await reader.readexactly(length - 1))
                size = (len(pdu) + 1).to_bytes(2, "big")
                writer.write(header[:4] + size + header[6:] + pdu)
        except asyncio.IncompleteReadError:
            writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        connection = backend.ModbusConnection(
            ModbusTcpParams(host="127.0.0.1", port=port), timeout=timeout
        )
        try:
            yield connection.for_unit(1), requests
        finally:
            await connection.close()


@pytest.mark.parametrize(
    ("call", "reply"),
    [
        pytest.param(lambda u: u.read_coils(10, 9), "01 01 ff", id="coils-short"),
        pytest.param(lambda u: u.read_coils(10, 8), "01 02 ff ff", id="coils-long"),
        pytest.param(
            lambda u: u.read_discrete_inputs(10, 9), "02 01 ff", id="discrete-short"
        ),
        pytest.param(
            lambda u: u.read_holding_registers(10, 2), "03 02 0001", id="holding-short"
        ),
        pytest.param(
            lambda u: u.read_holding_registers(10, 1),
            "03 04 0001 0002",
            id="holding-long",
        ),
        pytest.param(
            lambda u: u.read_input_registers(10, 2), "04 02 0001", id="input-short"
        ),
        pytest.param(
            lambda u: u.write_coil(10, True), "05 000b ff00", id="coil-address"
        ),
        pytest.param(lambda u: u.write_coil(10, True), "05 000a 0000", id="coil-value"),
        pytest.param(
            lambda u: u.write_register(10, 42), "06 000b 002a", id="register-address"
        ),
        pytest.param(
            lambda u: u.write_register(10, 42), "06 000a 0029", id="register-value"
        ),
        pytest.param(
            lambda u: u.diagnostics(0x0B), "08 000c 0001", id="diagnostics-sub-function"
        ),
        pytest.param(
            lambda u: u.write_coils(10, [True, False]),
            "0f 000b 0002",
            id="coils-address",
        ),
        pytest.param(
            lambda u: u.write_coils(10, [True, False]), "0f 000a 0001", id="coils-count"
        ),
        pytest.param(
            lambda u: u.write_registers(10, [42, 43]),
            "10 000b 0002",
            id="registers-address",
        ),
        pytest.param(
            lambda u: u.write_registers(10, [42, 43]),
            "10 000a 0001",
            id="registers-count",
        ),
        pytest.param(
            lambda u: u.read_file_record(1, 1, 2),
            "14 08 03 06 0001 03 06 0002",
            id="file-record-count",
        ),
        pytest.param(
            lambda u: u.mask_write_register(10, 1, 2),
            "16 000b 0001 0002",
            id="mask-address",
        ),
        pytest.param(
            lambda u: u.mask_write_register(10, 1, 2),
            "16 000a 0003 0002",
            id="mask-and",
        ),
        pytest.param(
            lambda u: u.mask_write_register(10, 1, 2),
            "16 000a 0001 0003",
            id="mask-or",
        ),
        pytest.param(
            lambda u: u.read_write_registers(10, 2, 20, [1]),
            "17 02 0001",
            id="read-write-short",
        ),
    ],
)
async def test_mismatched_reply_raises_without_a_retry(
    backend: ModuleType, call: Call, reply: str
) -> None:
    async with _unit_answering(backend, reply) as (unit, requests):
        with pytest.raises(ModbusProtocolError):
            await call(unit)
    assert len(requests) == 1


@pytest.mark.parametrize(
    ("call", "reply"),
    [
        pytest.param(
            lambda u: u.read_holding_registers(10, 1), "04 02 0001", id="read"
        ),
        pytest.param(
            lambda u: u.mask_write_register(10, 1, 2), "06 000a 0001", id="write"
        ),
    ],
)
async def test_reply_to_another_function_raises(
    backend: ModuleType, call: Call, reply: str
) -> None:
    # pymodbus 3.16 and later drop such a reply and wait for the timeout.
    async with _unit_answering(backend, reply, timeout=0.2) as (unit, requests):
        with pytest.raises((ModbusProtocolError, ModbusTimeoutError)):
            await call(unit)
    assert len(requests) == 1


async def test_matching_write_reply_is_accepted(backend: ModuleType) -> None:
    async with _unit_answering(backend, "06 000a 002a") as (unit, _):
        await unit.write_register(10, 42)


async def test_mask_write_reply_is_accepted(backend: ModuleType) -> None:
    async with _unit_answering(backend, "16 000a 0001 0002") as (unit, _):
        await unit.mask_write_register(10, 1, 2)
