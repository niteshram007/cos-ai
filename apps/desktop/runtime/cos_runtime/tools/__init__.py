"""All tools the runtime advertises to the cloud."""

from __future__ import annotations

from cos_runtime.tools.base import Tool
from cos_runtime.tools.browser import BROWSER_TOOLS
from cos_runtime.tools.computer import COMPUTER_TOOLS
from cos_runtime.tools.documents import DOCUMENT_TOOLS
from cos_runtime.tools.files import FILE_TOOLS
from cos_runtime.tools.shell import SHELL_TOOLS
from cos_runtime.tools.system import SYSTEM_TOOLS

ALL_TOOLS: list[Tool] = [
    *FILE_TOOLS,
    *DOCUMENT_TOOLS,
    *SHELL_TOOLS,
    *SYSTEM_TOOLS,
    *BROWSER_TOOLS,
    *COMPUTER_TOOLS,
]


def registry() -> dict[str, Tool]:
    return {t.name: t for t in ALL_TOOLS}
