"""Probe only: let the real-HOME guard run against a src without peek_config_path (v0.39.2)."""
p = "tests/utils/real_home_guard.py"
s = open(p).read()
old = "            lookups = [adapter.peek_config_path]\n"
new = ("            peek = getattr(adapter, \"peek_config_path\", None) or getattr(adapter, \"get_config_path\", None)\n"
       "            lookups = [peek] if callable(peek) else []\n")
assert old in s, "guard shape changed"
open(p, "w").write(s.replace(old, new))
print("guard shimmed")
