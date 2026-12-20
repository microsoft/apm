CONF stubs (VER rule on S133). These fragments reproduce open or unmerged security finds and are never
pushed to a public branch. cells.py exec's /opt/ver/conf/<name>.py at the marked _conf("<name>") points
when the file is present; without it the named cells report HARNESS-ERROR (KeyError). Obtain from VER.

name               bytes  sha256                                                            cells
apmhome_guard       1632  4fcdf25a8179c8126a929edbadd5776a9e0741c5cecef9f17756ebc763c27f9f  D9-APMHOME-guard (base: symlinked lifecycle lock)
hooks7270           5832  2ba3f5c61cd6942ac17738615d011a47b929d0fe9a7eca88b231a1f1b1649f9c  D9-7270-render, D9-7270-upgrade, D9-7270-deny, D9-7270-others
apmhome_guard2      2225  4120dbeeb37f5bc835b549219fb43ca6ac365e14d36ab81750a496e9114c9a2d  D9-APMHOME-guard (receipts link below linked home; overrides base)
t7303_hash.py      1877  27c2bef6f0b8cc5eb21020ae0fedc1fc30f131bdf3f96a82e02adf8d745f90c0  #7303/#7289 package-tree hash probe (link below hooks root into a package; unmerged)
