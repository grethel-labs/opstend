"""When things go badly wrong: OpsTend's own state, saved and brought back.

* `archive`: encrypted copies of everything the cluster knows, that only the person's
  recovery code can open;
* `rebuild`: starting again from such a copy on a new machine, or carrying on with one
  surviving voter when the majority is gone for good.
"""
