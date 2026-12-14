"""Personal skill selections for one checkout (pilot, #5757).

A personal profile is a saved, private list of packages whose skills a
developer applies to ONE checkout. Saved selections live under the APM home
(:mod:`.store`); what a checkout actually received lives in that checkout's
Git-private directory (``<git-dir>/apm/personal-skills.json``). Only
``apm profile`` and the ``apm list`` lens read this package: ``apm install``,
``apm audit``, ``apm pack`` and CI never do, and nothing here touches
``apm.yml``, ``apm.lock.yaml`` or ignore rules.
"""
