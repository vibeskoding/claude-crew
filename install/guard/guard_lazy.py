"""What crew-guard's modules build only when a call needs it: the hook is a new process for every tool call, and most calls
need a few of its 250 regular expressions and none of the modules below.

`from guard_lazy import re` gives a module `re` whose compile() waits for the first use of the pattern. That holds while the
module is loaded, for its constants. crew_guard.py then calls settle(), and from there on `re` is the real module: a pattern
built while a command is judged fails where it is compiled, so `except re.error` works. Standard library only; Python 3.8+.
"""
import importlib
import re as real_re


class LazyModule:
    """A module that is imported when one of its names is first read."""

    def __init__(self, name: str) -> None:
        self.__name__ = name

    def __getattr__(self, attribute: str):
        value = getattr(importlib.import_module(self.__name__), attribute)
        setattr(self, attribute, value)
        return value


class LazyPattern:
    """A regular expression that is compiled when it is first used; `.pattern` is known before that."""

    def __init__(self, pattern: str, flags: int = 0) -> None:
        self.pattern = pattern
        self._flags = flags

    def __getattr__(self, attribute: str):
        value = getattr(real_re.compile(self.pattern, self._flags), attribute)  # compiled once: `re` keeps it
        setattr(self, attribute, value)
        return value


class LazyRe(LazyModule):
    compile = staticmethod(LazyPattern)


re = LazyRe("re")
shlex, shutil, string, subprocess = map(LazyModule, ("shlex", "shutil", "string", "subprocess"))


def settle(namespace: dict) -> None:
    """Give a module that has been loaded the real `re`; this module keeps the lazy one for the modules after it."""
    if namespace is not globals() and namespace.get("re") is re:
        namespace["re"] = real_re
