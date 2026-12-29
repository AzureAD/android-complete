"""Compatibility module alias to leaf `tools.m365`."""
import sys
import tools.m365 as _target

sys.modules[__name__] = _target
