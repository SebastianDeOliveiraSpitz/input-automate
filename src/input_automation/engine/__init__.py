"""Pure-Python SPS logic engine: block registry, typed pins, wire graph, cyclic scan executor."""

from input_automation.engine.block import Block
from input_automation.engine.blocks import (
    ANDBlock,
    CTUBlock,
    EQBlock,
    GTBlock,
    LTBlock,
    MUXBlock,
    NEBlock,
    NOTBlock,
    ORBlock,
    PassThroughBlock,
    SRBlock,
    ThresholdBlock,
    TONBlock,
    XORBlock,
)
from input_automation.engine.io_blocks import InputBlock, OutputBlock
from input_automation.engine.pins import Pin, PinTypeError
from input_automation.engine.registry import BlockRegistry, default_registry
from input_automation.engine.scan import (
    InputReader,
    OutputWriter,
    ScanExecutor,
)
from input_automation.engine.wires import (
    DuplicateBlockError,
    DuplicateWireError,
    InputAlreadyDrivenError,
    UnknownBlockError,
    UnknownPinError,
    UnknownWireError,
    Wire,
    WireCycleError,
    WireGraph,
    WireGraphError,
    WireTypeError,
)
from input_automation.project.pins import PinDirection, PinDType

__all__ = [
    "Block",
    "Pin",
    "PinDType",
    "PinDirection",
    "PinTypeError",
    "BlockRegistry",
    "default_registry",
    "ScanExecutor",
    "InputReader",
    "InputBlock",
    "OutputBlock",
    "OutputWriter",
    "Wire",
    "WireGraph",
    "WireGraphError",
    "DuplicateBlockError",
    "UnknownBlockError",
    "UnknownPinError",
    "DuplicateWireError",
    "InputAlreadyDrivenError",
    "UnknownWireError",
    "WireCycleError",
    "WireTypeError",
    "ANDBlock",
    "CTUBlock",
    "EQBlock",
    "GTBlock",
    "LTBlock",
    "MUXBlock",
    "NEBlock",
    "NOTBlock",
    "ORBlock",
    "PassThroughBlock",
    "SRBlock",
    "TONBlock",
    "ThresholdBlock",
    "XORBlock",
]
