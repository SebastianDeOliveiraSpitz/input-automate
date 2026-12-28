"""PySide6 GUI. The SPS/PLC canvas (CanvasWindow) is the app's main window."""

from input_automation.gui.canvas import BlockCanvas
from input_automation.gui.palette import BlockPalette
from input_automation.gui.properties import PropertiesPanel
from input_automation.gui.window import CanvasWindow

__all__ = ["BlockCanvas", "BlockPalette", "CanvasWindow", "PropertiesPanel"]
