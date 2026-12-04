"""Compatibility module alias to leaf `tools.schedule`."""
import sys
import tools.schedule as _target

sys.modules[__name__] = _target
