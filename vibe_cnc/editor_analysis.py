"""GUI-free ownership of the editor parser, pending source and latest analysis."""

from copy import deepcopy

from .ir import ProgramAnalysis
from .tool_data import load_parser_tools


class EditorAnalysis:
    def __init__(self, control, chuck, *, tools=None, tools_available=None):
        self.control = control
        self.chuck = chuck
        if tools is None:
            tools, available = load_parser_tools()
            if tools_available is None:
                tools_available = available
        self._use_tools(tools, True if tools_available is None else tools_available)
        self.source = None
        self.current = self._snapshot()
        self._external = False

    def _use_tools(self, tools, available):
        self._tools = deepcopy(tools)
        self._available = available
        self.parser = self.control.new_parser(self.chuck.face, self.chuck.diameter,
                                              tools=self._tools, tools_available=available)

    def _snapshot(self, **fields):
        return ProgramAnalysis(control_id=self.control.id, chuck_z=self.chuck.face,
                               chuck_diameter=self.chuck.diameter,
                               tool_items=dict(self._tools), tools_available=self._available, **fields)

    def load(self, analysis):
        """Display a supplied snapshot until a new editor source is requested."""
        self.source = None
        self.current = analysis
        self._external = True

    def lint_input(self):
        """Use editor tools even when the displayed snapshot came from elsewhere."""
        return self._snapshot() if self._external else self.current

    def refresh(self):
        if self.source is None:
            return self.current
        if (not self._external and not self.current.parse_error
                and self.current.matches(self.source, self.control.id, self.chuck)):
            return self.current
        self._external = False
        previous_blocks = getattr(self.parser, "blocks", ())
        try:
            self.current = self.parser.analyze(self.source)
        except Exception as exc:
            blocks = getattr(self.parser, "blocks", ())
            if blocks is previous_blocks:
                blocks = ()
            self.current = self._snapshot(source=self.source, blocks=blocks,
                                          parse_error=f"{type(exc).__name__}: {exc}")
        return self.current

    def set_tools(self, tools, available=None):
        if available is None:
            available = self._available
        self._use_tools(tools, available)
        if self._external and self.source is None:
            return self.current
        self.current = self._snapshot()
        return self.refresh()
