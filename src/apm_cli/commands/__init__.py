"""Commands package for APM CLI.

Deliberately empty: each verb module loads on dispatch (see ``cli._LazyCommand``),
so importing one command never imports another.
"""
