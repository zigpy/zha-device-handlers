"""Types used to serialize and deserialize XBee frames."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self

import zigpy.types as t


class ATCommandName(bytes):
    """The two ASCII characters of an AT command, e.g. `b"D0"`."""

    def serialize(self) -> bytes:
        """Serialize the command name."""
        return self

    @classmethod
    def deserialize(cls, data: bytes) -> tuple[Self, bytes]:
        """Deserialize the command name."""
        return cls(data[:2]), data[2:]


class BigEndianEUI64(t.EUI64):
    """An IEEE address, serialized most significant byte first."""

    def serialize(self) -> bytes:
        """Serialize the address."""
        return super().serialize()[::-1]

    @classmethod
    def deserialize(cls, data: bytes) -> tuple[Self, bytes]:
        """Deserialize the address."""
        ieee, rest = t.EUI64.deserialize(data[:8][::-1])
        return cls(ieee), data[8:]


class RemoteATCommandOptions(t.bitmap8):
    """Options of a remote AT command request."""

    ApplyChanges = 0x02


class ATCommandStatus(t.enum8):
    """Status of an AT command response."""

    OK = 0
    ERROR = 1
    INVALID_COMMAND = 2
    INVALID_PARAMETER = 3
    TX_FAILURE = 4


class RemoteATCommandRequest(t.Struct):
    """Remote AT command request, as XBee modules send it to each other."""

    frame_type: t.uint8_t
    reserved: t.uint8_t
    options: RemoteATCommandOptions
    frame_id: t.uint8_t
    src_ieee: BigEndianEUI64
    src_nwk: t.uint16_t_be
    command: ATCommandName
    parameter: t.Bytes


class RemoteATCommandResponse(t.Struct):
    """Remote AT command response, as XBee modules send it to each other."""

    frame_id: t.uint8_t
    command: ATCommandName
    status: ATCommandStatus
    value: t.Bytes


class ATString(str):
    """A string of printable ASCII characters."""

    def serialize(self) -> bytes:
        """Serialize the string."""
        return self.encode("ascii")

    @classmethod
    def deserialize(cls, data: bytes) -> tuple[Self, bytes]:
        """Deserialize the string."""
        return cls(data.decode("ascii")), b""


class PinMode(t.enum8):
    """Mode of an I/O pin."""

    Disabled = 0x00
    # A function of the pin itself, e.g. the commissioning button, RTS, CTS or SPI
    Peripheral = 0x01
    # ADC on D0 - D3, PWM output on P0 and P1
    Analog = 0x02
    DigitalInput = 0x03
    DigitalOutputLow = 0x04
    DigitalOutputHigh = 0x05


class NetworkReset(t.enum8):
    """Scope of a network reset."""

    Node = 0x00
    Network = 0x01


DIGITAL_PIN_COUNT = 15
ANALOG_SAMPLE_COUNT = 8


@dataclass(frozen=True, kw_only=True)
class IOSample:
    """An I/O sample: the states of the digital pins and the analog samples."""

    digital_samples: tuple[bool | None, ...]
    analog_samples: tuple[int | None, ...]

    @classmethod
    def deserialize(cls, data: bytes) -> tuple[Self, bytes]:
        """Deserialize a sample set, the states of unsampled pins are `None`."""
        sample_sets, data = t.uint8_t.deserialize(data)
        if sample_sets != 1:
            raise ValueError("Number of sets is not 1")

        digital_mask, data = t.uint16_t_be.deserialize(data)
        analog_mask, data = t.uint8_t.deserialize(data)

        digital_values = 0
        if digital_mask:
            digital_values, data = t.uint16_t_be.deserialize(data)

        digital_samples = tuple(
            bool(digital_values >> pin & 1) if digital_mask >> pin & 1 else None
            for pin in range(DIGITAL_PIN_COUNT)
        )

        analog_samples: list[int | None] = []
        for pin in range(ANALOG_SAMPLE_COUNT):
            if analog_mask >> pin & 1:
                value, data = t.uint16_t_be.deserialize(data)
                analog_samples.append(int(value))
            else:
                analog_samples.append(None)

        return (
            cls(digital_samples=digital_samples, analog_samples=tuple(analog_samples)),
            data,
        )

    def as_legacy_dict(self) -> dict[str, list[int | None]]:
        """Return the sample as the quirk exposed it in events before."""
        return {
            "digital_samples": [
                None if value is None else int(value) for value in self.digital_samples
            ],
            "analog_samples": list(self.analog_samples),
        }
